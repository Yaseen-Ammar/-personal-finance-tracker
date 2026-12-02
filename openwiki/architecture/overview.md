---
type: architecture
title: Application Architecture
description: How the Ledgerly Flask app is assembled and layered. Covers the application factory, extension wiring, blueprint map, thin routes that call services, the ServiceError/flash convention, ownership and commit helpers, Jinja globals, and the after-request security headers.
tags: [architecture, flask, application-factory, blueprints, services, layering]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-8c81b1b875c9c2d42285e6f0
    resource: repo://app/__init__.py
  - id: openwiki-source-f6aa84746d662d4d7e126196
    resource: repo://app/accounts/__init__.py
  - id: openwiki-source-99f4749869ce1414147ecc3e
    resource: repo://app/accounts/routes.py
  - id: openwiki-source-fadd874fd8c4ceeb8d1457b7
    resource: repo://app/extensions.py
  - id: openwiki-source-bff11afbb0300837db6cfc9f
    resource: repo://app/forms_common.py
  - id: openwiki-source-a5ce1d33d7323f82890b0443
    resource: repo://app/main/__init__.py
  - id: openwiki-source-6ff59aed575eade9edcd9b20
    resource: repo://app/main/routes.py
  - id: openwiki-source-e2b5d0bf76ddd6cff6cdf773
    resource: repo://app/services/common.py
  - id: openwiki-source-ed999737ca06d5a59d74708e
    resource: repo://app/transactions/routes.py
  - id: openwiki-source-964f2b3bd867779c1c959041
    resource: repo://tests/test_authz.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Application Architecture

Ledgerly is a server-rendered Flask 3 application that stores its data in MySQL 8 through Flask-SQLAlchemy. There is no JSON API: every page is a Jinja template, and every write is an HTML form POST protected by CSRF. The code is split into three layers:

```
blueprints (app/<feature>/routes.py, forms.py)   HTTP, WTForms, flash + redirect
        │  call
services   (app/services/*.py)                   business rules, validation, queries
        │  use
models     (app/models/*.py)                     SQLAlchemy tables and DB constraints
```

Routes stay thin. They parse and validate the form, call one service function, turn a `ServiceError` into a flashed message, and redirect or re-render. Rules such as "archive only at zero balance" or "default categories are immutable" live only in the services, so the same rule applies no matter which route calls it.

## Application factory

`create_app(config_name=None)` in `app/__init__.py` is the only way an app is built. `wsgi.py` calls it for `flask run`, `scripts/check_db.py` calls it with `"development"`, and the test fixture calls it with `"testing"`.

The factory runs these steps in order:

1. **Choose the config class.** It uses `config_name`, falls back to the `FLASK_ENV` environment variable, and defaults to `"development"`. An unknown name raises `ValueError`. The classes live in `config.py` (see [Setup, Configuration and Database Operations](../operations/setup-and-configuration.md)).
2. **Resolve secrets at runtime.** For every config except `testing`, it sets `SECRET_KEY` from `BaseConfig.secret_key()` and `SQLALCHEMY_DATABASE_URI` from `build_database_url()`. Both raise `ConfigError` if a required variable is missing. The testing config supplies its own key and an in-memory SQLite URI.
3. **Validate currency settings.** `validate_currency_settings()` checks `CURRENCY_CODE` and `CURRENCY_LOCALE` with Babel and writes back the normalised values. A bad value stops start-up with a clear `ConfigError` (see [Money, Validation and Currency Display](../concepts/money-and-validation.md)).
4. **Bind the extensions.** It calls `db.init_app`, `login_manager.init_app` and `csrf.init_app`. The instances are created unbound in `app/extensions.py`, so models and blueprints can import `db` without a circular import.
5. **Import `app.models`.** This registers every table on the metadata. It must happen before `migrate.init_app(app, db)` so Alembic autogenerate sees the whole schema (see [Data Model and Schema](data-model.md)).
6. **Register the nine blueprints** listed below.
7. **Install Jinja helpers, the 404 handler and the after-request hook.**

## Blueprint map

| Blueprint | URL prefix | Login enforcement | Service module(s) | Wiki page |
|---|---|---|---|---|
| `auth` | `/auth` | none (public); `logout` uses `@login_required` | `auth_service` | [Authentication and Sessions](../security/authentication.md) |
| `main` | `/` | `/` is public (redirects); `/dashboard` uses `@login_required` | `account_service`, `analytics_service`, `budget_service`, `chart_data` | [Dashboard and Analytics](../reporting/analytics-and-dashboard.md) |
| `accounts` | `/accounts` | `protected_blueprint` | `account_service` | [Accounts and Derived Balances](../domain/accounts-and-balances.md) |
| `categories` | `/categories` | `protected_blueprint` | `category_service` | [Transactions and Categories](../domain/transactions-and-categories.md) |
| `transactions` | `/transactions` | `protected_blueprint` | `transaction_service` | [Transactions and Categories](../domain/transactions-and-categories.md) |
| `transfers` | `/transfers` | `protected_blueprint` | `transfer_service` | [Transfers Between Accounts](../domain/transfers.md) |
| `budgets` | `/budgets` | `protected_blueprint` | `budget_service` | [Monthly Category Budgets](../domain/budgets.md) |
| `analytics` | `/analytics` | `protected_blueprint` | `analytics_service`, `chart_data` | [Dashboard and Analytics](../reporting/analytics-and-dashboard.md) |
| `reports` | `/reports` | `protected_blueprint` | `report_service` | [Reports and CSV Export](../reporting/reports-and-csv-export.md) |

Each feature package follows the same pattern. `__init__.py` creates `bp` and then imports `routes` so the routes register themselves on it. `forms.py` holds the WTForms classes, and `routes.py` holds the view functions.

### `protected_blueprint`

`app/forms_common.py` provides `protected_blueprint(name, import_name, **kwargs)`. It returns a `Blueprint` with a `before_request` hook wrapped in `@login_required`. Every route on a blueprint built this way requires a signed-in user, so a new route cannot accidentally go public because someone forgot a decorator. `tests/test_authz.py` walks the real URL map and asserts that every rule on the protected blueprints redirects anonymous requests to `/auth/login`. See [Access Control, Data Isolation and Hardening](../security/access-control-and-hardening.md).

## Service-layer conventions

`app/services/common.py` holds three helpers that every write service uses.

- **`ServiceError`** is a business-rule failure whose message is safe to show to the user. Validation helpers (`app/services/validation.py`) and services raise it. Routes catch it and call `flash(str(exc), "danger")`.
- **`get_owned_or_404(model, record_id, user_id)`** selects a row by `id` **and** `user_id`. If nothing matches it calls `abort(404)`. A 404 (rather than 403) means the response never reveals that another user's record with that id exists.
- **`commit(action)`** commits the session. On any `SQLAlchemyError` it rolls back, logs only the exception **class name** together with the `action` text, and raises a generic `ServiceError("Something went wrong while saving your changes...")`. SQLAlchemy error messages embed SQL and bound parameters (descriptions, amounts), so they are deliberately kept out of the logs.

Most services take `user_id` as their first argument and add `Model.user_id == user_id` to every query. Inputs that carry several fields are passed as frozen dataclasses: `TransactionInput`, `TransactionFilters`, `TransferInput` and `ReportFilters`. Read-side results are frozen dataclasses with derived properties, for example `PeriodTotals.net` and `BudgetLine.status`.

Services also call each other:

- `transaction_service` reuses `account_service.get_active_account` for the archived-account check.
- `auth_service` calls `category_service.seed_default_categories` during sign-up.
- `budget_service` and `report_service` build on `analytics_service` aggregates.
- `chart_data` converts analytics results into chart payloads.

### The route pattern

The edit routes all follow the same shape:

1. Load the record with `get_owned_or_404`.
2. Redirect early if it is locked (an archived account, a default category).
3. Build the form pre-filled from the record.
4. On `validate_on_submit()`, call the service inside `try / except ServiceError`.
5. Flash success and redirect, or fall through and re-render with the flashed error.

Create routes do the same without step 1. Destructive actions are POST-only. In the browser they go through the shared confirmation modal (see [Templates, UI and Client Scripts](../frontend/templates-and-ui.md)).

Forms that offer a choice of records are built by a `for_user(user_id, ...)` classmethod (`TransactionForm`, `TransferForm`, `BudgetCreateForm`, the filter forms). It fills the select choices only with that user's own records. A forged id then fails WTForms' "Not a valid choice" check before the service runs, and the service checks ownership again on its own.

## Jinja environment and request hooks

`create_app` registers:

- **filter `currency`** → `format_money`, which formats a `Decimal` using the configured currency and locale;
- **globals** `currency_symbol`, `currency_code`, `page_url` and `month_names`;
- **`page_url(page)`**, which rebuilds the current endpoint's URL with every active query argument kept and only `page` replaced. Paginated, filtered lists use it to keep their filters across pages.

There is one error handler, for **404**, which renders `templates/errors/404.html`. No custom 500 page exists yet; the README roadmap lists one for phase 6.

`_set_security_headers` runs after every request. It sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: strict-origin-when-cross-origin` (using `setdefault`, so a view can override them). When the user is authenticated it also sets `Cache-Control: no-store`, so the Back button cannot show financial pages after logout.

## Where to go next

- How rows are owned and constrained: [Data Model and Schema](data-model.md)
- How amounts and dates are validated: [Money, Validation and Currency Display](../concepts/money-and-validation.md)
- How isolation is enforced across all layers: [Access Control, Data Isolation and Hardening](../security/access-control-and-hardening.md)
- Templates, macros and scripts: [Templates, UI and Client Scripts](../frontend/templates-and-ui.md)
