---
type: security
title: Access Control, Data Isolation and Hardening
description: How Ledgerly keeps each user's financial data private. Login is enforced per blueprint, queries are scoped by user_id, ownership lookups return 404, form choices are limited to the user's own records, services re-check ownership, and composite foreign keys reject cross-user rows. Also covers CSRF, security headers, log redaction, safe SQL patterns, redirect checks, CSV injection protection, and the tests for each.
tags: [security, authorization, data-isolation, multi-tenant, csrf, hardening]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-8c81b1b875c9c2d42285e6f0
    resource: repo://app/__init__.py
  - id: openwiki-source-8686f7972c51dfa0f92ffe1c
    resource: repo://app/auth/routes.py
  - id: openwiki-source-0ca79ab1db8343ed6c80c1a7
    resource: repo://app/auth/utils.py
  - id: openwiki-source-87edf620fb139e91271d8f5e
    resource: repo://app/budgets/forms.py
  - id: openwiki-source-fadd874fd8c4ceeb8d1457b7
    resource: repo://app/extensions.py
  - id: openwiki-source-bff11afbb0300837db6cfc9f
    resource: repo://app/forms_common.py
  - id: openwiki-source-e2b5d0bf76ddd6cff6cdf773
    resource: repo://app/services/common.py
  - id: openwiki-source-d636f23be0d4d301bd97c7a8
    resource: repo://app/transactions/forms.py
  - id: openwiki-source-ed999737ca06d5a59d74708e
    resource: repo://app/transactions/routes.py
  - id: openwiki-source-bbbb757758dc109f3a4477fc
    resource: repo://config.py
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-e88d71bc921e1d285f34c823
    resource: repo://tests/test_access_control.py
  - id: openwiki-source-964f2b3bd867779c1c959041
    resource: repo://tests/test_authz.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Access Control, Data Isolation and Hardening

Ledgerly is multi-user: everyone's data lives in the same tables, and each row carries a `user_id`. Isolation relies on **several independent layers**, so if one layer misses a check, the next one still catches it. Authentication itself (sign-up, sign-in, sessions) is covered in [Authentication and Sessions](authentication.md).

## The layers

| # | Layer | Mechanism | Where |
|---|---|---|---|
| 1 | Must be signed in | `protected_blueprint` runs `login_required` in `before_request` for every route on the accounts, categories, transactions, transfers, budgets, analytics and reports blueprints. `/dashboard` and `/auth/logout` use the decorator directly. | `app/forms_common.py` |
| 2 | Only see your own rows | Every service query adds `Model.user_id == user_id` (lists, searches, aggregates, exports) | `app/services/*.py` |
| 3 | Can't address others' rows | `get_owned_or_404(model, id, user_id)` matches on id **and** owner and returns **404, not 403**, so the response doesn't reveal that the id exists | `app/services/common.py` |
| 4 | Can't submit others' ids | `for_user()` form builders fill select choices only from the user's records, so a forged id fails "Not a valid choice" | `TransactionForm`, `TransferForm`, `BudgetCreateForm`, filter forms |
| 5 | Services check again | Write services look up the referenced account or category with `user_id` (`get_active_account`, `_validated`, `create_transfer`'s locked select, `create_budget`). Read services call `validate_scope` before trusting ids from a URL. | services |
| 6 | Database backstop | Composite FKs `(user_id, account_id)` / `(user_id, category_id)` → `parent(user_id, id)` make MySQL reject any row whose references belong to another user | models, see [Data Model and Schema](../architecture/data-model.md) |

Layer 6 has been tested by bypassing the application: inserting a cross-user transaction, transfer or budget directly through the ORM raises `IntegrityError` (`tests/test_models.py`, `tests/test_transfers.py`).

### Adding a feature safely

- Create its blueprint with `protected_blueprint(...)`. `test_every_phase3_route_requires_login` walks `app.url_map` for these blueprints, so a new route is covered automatically. If you add a new protected blueprint name, add it to `PROTECTED_BLUEPRINTS` in that test.
- Pass `current_user.id` into the service, and give every query a `user_id` predicate.
- Load records by id with `get_owned_or_404`.
- Build select choices with a `for_user` classmethod, and check ownership again in the service.
- If the table references an account or category, use a composite FK on `(user_id, ...)`.

## CSRF

`CSRFProtect` is enabled globally (`WTF_CSRF_ENABLED=True` except in the testing config). Every state-changing route is POST-only and its form includes `csrf_token`. That covers create, edit, delete, archive, restore, budget copy and logout. The shared confirmation modal and the logout form embed the token explicitly. GET filter forms (`TransactionFilterForm`, `ReportFilterForm`) turn CSRF off because they change nothing, but they are still validated. `tests/test_authz.py` and `tests/test_budget_pages.py` send POSTs with CSRF enabled and no token, and assert a 400 with nothing changed.

## HTTP hardening

`_set_security_headers` (in `app/__init__.py`) adds the following to every response:

- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`, which prevents clickjacking through framing
- `Referrer-Policy: strict-origin-when-cross-origin`
- `Cache-Control: no-store` **when the user is authenticated**, so the Back button can't show financial pages after logout

Session and remember cookies are `HttpOnly` and `SameSite=Lax`, and `Secure` in production (see [Setup, Configuration and Database Operations](../operations/setup-and-configuration.md)). Bootstrap and Chart.js load from a CDN with Subresource Integrity hashes (see [Templates, UI and Client Scripts](../frontend/templates-and-ui.md)). No Content-Security-Policy header is set at present.

## Safe query and redirect patterns

- **SQL** goes through the SQLAlchemy ORM and Core only, with no raw string SQL in services. User-chosen sorting maps through a fixed whitelist (`transaction_service.SORTS`) to prepared `ORDER BY` clauses. Search text is escaped for `LIKE` (`\`, `%`, `_`) and bound with `ESCAPE '\'` (see [Transactions and Categories](../domain/transactions-and-categories.md)).
- **URL parameters** are parsed defensively. `parse_month` and `parse_year` accept only ASCII digits. Filter forms ignore invalid fields. Pagination uses `error_out=False` and clamps the page to at least 1. Tests run crafted query strings and assert they never cause a 500.
- **Redirects.** `is_safe_redirect(target)` allows only same-site relative paths. It rejects absolute URLs, scheme-relative `//host` targets and any backslash (`/\evil.com`). It guards `?next=` after login and the `next` field after deleting a transaction. The CSV export error redirect passes only four whitelisted keys to `url_for`, so `_external`, `_scheme` and `_anchor` can't be injected (see [Reports and CSV Export](../reporting/reports-and-csv-export.md)).
- **Output.** Jinja autoescapes all templates. Chart data is embedded with `|tojson`, which escapes `<`, `>`, `&` and `'`. The confirmation modal sets its text with `textContent`. Tests render hostile names (`<script>`, quotes) and check that they come out escaped.

## Data-protective error handling

- `services.common.commit()` logs only `type(exc).__name__` plus a fixed action string. It never logs the SQLAlchemy message, which would contain SQL and bound values such as descriptions and amounts. The user sees a generic message. `tests/test_transfers.py` asserts that a secret description appears in neither the log nor the error.
- Missing configuration produces a `ConfigError` that names the variable, never its value. The database URL's `repr` masks the password, and `scripts/check_db.py` prints only the driver's short error message.
- `User.__repr__` never includes the password hash.

## CSV formula injection

User-entered text in exports (account names, category names, descriptions) passes through `safe_cell`. Any value starting with `= + - @`, a tab or a carriage return gets a leading `'`, so spreadsheets show it as text instead of running it as a formula. Export filenames are built only from validated dates. See [Reports and CSV Export](../reporting/reports-and-csv-export.md).

## Known gaps

The README roadmap lists these as phase 6 work, still to do:

- **no login rate limiting or lockout**;
- **no custom 500 page**.

The `restore` and `archive` account routes, and some other POST routes, accept a request for an id without going through a form object. Their protection comes from CSRF plus `get_owned_or_404` inside the service.

## Tests that pin these guarantees

- `tests/test_authz.py`:
  - every route on the protected blueprints redirects anonymous users to login, found by walking the real URL map;
  - every cross-user GET and POST on another user's records returns 404 and changes nothing;
  - other users' data never appears in any list;
  - a user can't book a transaction into another user's account or category, or move their own transaction into another user's account;
  - POSTs without a CSRF token get a 400;
  - unknown pages render the friendly 404.
- `tests/test_access_control.py`:
  - anonymous redirects with `next`;
  - signed-in users are bounced away from the login and register pages;
  - logout requires authentication;
  - `no-store` on authenticated pages, and the presence of the security headers;
  - `HttpOnly` and `SameSite=Lax` cookie flags;
  - a forged session cookie is not authenticated.
- Per-feature isolation tests in `test_balances.py`, `test_analytics_service.py`, `test_dashboard.py`, `test_analytics_page.py`, `test_reports.py`, `test_budget_service.py` and `test_budget_pages.py`.

See [Test Suite and Testing Procedures](../testing/test-suite.md) for the fixtures (`alice_client`, `bob_client`, the `world` fixture) that these tests use.
