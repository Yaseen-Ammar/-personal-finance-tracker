---
type: quickstart
title: Ledgerly Quickstart
description: The entry point to the Ledgerly wiki. Ledgerly is a server-rendered Flask and MySQL 8 personal finance tracker. This page summarises the architecture and core invariants, shows how to run and test the app, and maps common tasks to the wiki pages that cover them.
tags: [quickstart, overview, navigation, flask, mysql]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-8c81b1b875c9c2d42285e6f0
    resource: repo://app/__init__.py
  - id: openwiki-source-bbbb757758dc109f3a4477fc
    resource: repo://config.py
  - id: openwiki-source-e44eab9a26f9187df819fc2a
    resource: repo://pytest.ini
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-373640cd8a0886cee69db282
    resource: repo://requirements.txt
  - id: openwiki-source-2720b0981a8acaf12af859c4
    resource: repo://wsgi.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Ledgerly Quickstart

**Ledgerly** is a personal finance web app built with **Flask 3** and **MySQL 8**. Each user can:

- keep several accounts and record income and expenses in categories;
- move money between their own accounts;
- set monthly budgets per category;
- read a monthly dashboard and yearly analytics;
- export filtered reports as CSV.

Pages are rendered on the server with Jinja and Bootstrap 5, and Chart.js adds charts. There is no JSON API.

## The system in one paragraph

`create_app()` (`app/__init__.py`) builds the app from a config class in `config.py`, binds Flask-SQLAlchemy, Flask-Login, Flask-WTF CSRF and Flask-Migrate, and registers nine blueprints. Each feature blueprint under `app/<feature>/` keeps its routes thin: it validates a WTForms form, calls one function in `app/services/`, turns any `ServiceError` into a flashed message, and redirects. Services hold every business rule and filter every query by `user_id`. Models in `app/models/` add database-level guarantees, most importantly composite `(user_id, id)` foreign keys that stop one user's rows from referencing another user's data. See [Application Architecture](architecture/overview.md).

## Core invariants

These rules come up on almost every page of this wiki:

- **Money is exact.** Amounts are stored as `DECIMAL(14,2)` and computed with `Decimal`. Floats are rejected. See [Money, Validation and Currency Display](concepts/money-and-validation.md).
- **Balances are derived.** An account's balance is opening balance + income − expenses + transfers in − transfers out. It is never stored. See [Accounts and Derived Balances](domain/accounts-and-balances.md).
- **Transfers are not income or expense.** Each transfer is one row in its own table. See [Transfers Between Accounts](domain/transfers.md).
- **Archived history stays.** Archiving freezes an account and removes it from the total balance, but its past flows remain in analytics, budgets and reports. See [Dashboard and Analytics](reporting/analytics-and-dashboard.md).
- **Per-user isolation is layered.** Login is required per blueprint, queries are scoped by owner, lookups return 404 for other users' records, form choices are limited to the user's own records, services check ownership again, and database FKs back it all up. See [Access Control, Data Isolation and Hardening](security/access-control-and-hardening.md).

## Run it

```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env        # set SECRET_KEY and MYSQL_* values
python -m scripts.check_db         # verify the MySQL connection
flask db upgrade                   # create or upgrade tables
flask run --debug                  # http://127.0.0.1:5000
```

`create_app` refuses to start if `SECRET_KEY`, `MYSQL_USER`, `MYSQL_PASSWORD` or `MYSQL_DATABASE` is missing, or if the currency settings are invalid. A deployment must set `FLASK_ENV=production`, which turns on secure (HTTPS-only) cookies and turns off debug. Details are in [Setup, Configuration and Database Operations](operations/setup-and-configuration.md).

## Test it

```powershell
pytest                                                   # in-memory SQLite, no MySQL needed
pytest --cov=app --cov=config --cov-report=term-missing
```

Fixtures, the Alice and Bob helpers, and what SQLite can't verify are described in [Test Suite and Testing Procedures](testing/test-suite.md).

## Where to go for a task

| You want to… | Read |
|---|---|
| Understand the app factory, blueprints, service conventions, headers | [Application Architecture](architecture/overview.md) |
| Add or change a table, constraint or migration | [Data Model and Schema](architecture/data-model.md) |
| Validate a new amount, date or text field, or change currency display | [Money, Validation and Currency Display](concepts/money-and-validation.md) |
| Change sign-up, login, password rules or sessions | [Authentication and Sessions](security/authentication.md) |
| Add a protected route or feature without leaking data | [Access Control, Data Isolation and Hardening](security/access-control-and-hardening.md) |
| Change balances, archiving or account rules | [Accounts and Derived Balances](domain/accounts-and-balances.md) |
| Change transactions, search and filters, or category rules | [Transactions and Categories](domain/transactions-and-categories.md) |
| Change how money moves between accounts | [Transfers Between Accounts](domain/transfers.md) |
| Change budget limits, status thresholds or copy behaviour | [Monthly Category Budgets](domain/budgets.md) |
| Change dashboard figures, analytics, period parsing or chart data | [Dashboard and Analytics](reporting/analytics-and-dashboard.md) |
| Change report filters or CSV exports | [Reports and CSV Export](reporting/reports-and-csv-export.md) |
| Change templates, macros, scripts, charts or styling | [Templates, UI and Client Scripts](frontend/templates-and-ui.md) |
| Configure environments, check the DB, run migrations | [Setup, Configuration and Database Operations](operations/setup-and-configuration.md) |
| Write or run tests | [Test Suite and Testing Procedures](testing/test-suite.md) |

## Repository layout

```
app/
  __init__.py      application factory, Jinja helpers, 404 handler, security headers
  extensions.py    db (with constraint naming convention), migrate, login_manager, csrf
  forms_common.py  protected_blueprint, shared form validators
  currency.py      Babel-based currency formatting and validation
  models/          User, Account, Category, Transaction, Transfer, Budget
  services/        business rules: accounts, transactions, transfers, categories, budgets,
                   analytics, reports, chart_data, periods, validation, common
  auth/ main/ accounts/ transactions/ transfers/ categories/ budgets/ analytics/ reports/
  templates/ static/
migrations/        Alembic (Flask-Migrate) revisions
scripts/check_db.py  MySQL connectivity check
tests/             pytest suite
config.py          environment-driven configuration classes
wsgi.py            entry point (flask run / python wsgi.py)
```

## Status and roadmap

According to the README roadmap, phases 1–5 are complete: setup, authentication, accounts, transactions, transfers, categories, dashboard, analytics, reports and budgets. Phase 6 (hardening, login rate limiting, a custom 500 page) and phase 7 (polish and docs) are still open. The README's status blurb near the top still calls budgets "the next phase", but the code and roadmap show budgets as shipped. Known limitations:

- charts need a CDN connection;
- transfers can't be edited;
- accounts and users can't be deleted;
- budgets are per month only, with no rollover.
