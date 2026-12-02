---
type: testing
title: Test Suite and Testing Procedures
description: How the Ledgerly pytest suite runs and how to extend it. Covers the in-memory SQLite testing config, foreign-key enforcement, per-request app contexts, the CSRF-enabled client, the data helpers and Alice/Bob fixtures, which test module covers which subsystem, URL-map-driven auth coverage, and what SQLite cannot verify compared with MySQL.
tags: [testing, pytest, fixtures, sqlite, coverage, tdd]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:47:09.626Z
sources:
  - id: openwiki-source-dbadad37769c11d8e417d567
    resource: repo://app/services/transfer_service.py
  - id: openwiki-source-bbbb757758dc109f3a4477fc
    resource: repo://config.py
  - id: openwiki-source-e44eab9a26f9187df819fc2a
    resource: repo://pytest.ini
  - id: openwiki-source-f0a6e7dc03522b2682f88655
    resource: repo://tests/conftest.py
  - id: openwiki-source-964f2b3bd867779c1c959041
    resource: repo://tests/test_authz.py
  - id: openwiki-source-38499cf88f4803fa3d994d8c
    resource: repo://tests/test_transfers.py
generated: { by: "claude-code", at: "2026-12-02T12:47:09.626Z" }
---

# Test Suite and Testing Procedures

The suite is plain **pytest** under `tests/`. `pytest.ini` sets `testpaths = tests` and `pythonpath = .`, so `app` and `config` import without installing the package. In this checkout `pytest --collect-only` reports **554 collected tests**; the README states 450+ and about 98% coverage. The suite needs no MySQL server and no `.env` file.

## Running

```powershell
pytest                                                   # full suite
pytest tests/test_transfers.py -q                        # one subsystem
pytest -k "budget and status"                            # by keyword
pytest --cov=app --cov=config --cov-report=term-missing  # with coverage (pytest-cov)
```

## How the test app is built

### Config

`create_app("testing")` selects `TestingConfig` (see [Setup, Configuration and Database Operations](../operations/setup-and-configuration.md)):

- `SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"`, so each app gets a fresh, private database;
- a fixed `SECRET_KEY`, so no environment variables are needed;
- `WTF_CSRF_ENABLED = False`, so ordinary tests can post forms without tokens;
- `PASSWORD_HASH_METHOD = "pbkdf2:sha256:1000"`, cheap so the suite runs in seconds;
- `CURRENCY_CODE = "USD"` and `CURRENCY_LOCALE = "en_US"`, pinned so a developer's `.env` can't change the expected output.

### Fixtures in `tests/conftest.py`

- **`app`** builds the testing app, opens an app context, runs `db.create_all()`, yields, then removes the session and runs `db.drop_all()`. Tests build the schema from the models, **not** from Alembic migrations.
- **Foreign keys on SQLite.** A global `Engine` `connect` listener runs `PRAGMA foreign_keys=ON` for sqlite3 connections. Without it SQLite would ignore every FK, and the composite-ownership and `RESTRICT` tests would pass without testing anything (see [Data Model and Schema](../architecture/data-model.md)).
- **`IsolatedClient`** is the app's `test_client_class`. Each request runs inside its **own** app context. The `app` fixture keeps one context open so tests can use `db.session` directly. Without the isolated client, requests would share `g` (where Flask-Login caches the current user) and the SQLAlchemy session with the test and with each other, which real traffic never does.
- **`client`** is an anonymous `IsolatedClient`.
- **`csrf_client`** is the same client but sets `WTF_CSRF_ENABLED = True`, for tests that check CSRF enforcement.

### Data vocabulary

| Helper / fixture | Meaning |
|---|---|
| `make_user`, `make_account`, `make_category`, `make_transaction` | Raw ORM inserts that skip the services. Used for model and constraint tests. |
| `user` / `other_user` | Alice (`alice@example.com`) and Bob (`bob@example.com`), password `PASSWORD = "Sup3rSecret!"` |
| `seed(user)`, `seeded_user`, `seeded_other` | The same users with their default categories seeded |
| `add_account(user, name, opening, kind)` | Calls `account_service.create_account` |
| `add_txn(user, account, category_name, amount, on=JUNE, desc="")` | Calls `transaction_service.create_transaction`; the type comes from the category |
| `add_transfer(user, source, target, amount, on=JUNE)` | Calls `transfer_service.create_transfer` |
| `category_of(user, name)` | Looks up a seeded category by name |
| `balance_of(user, account)` | Expires the session, then reads `account_balances` |
| `login(client, ...)`, `client_for(app, email)` | Logs in through `POST /auth/login` |
| `alice_client` / `bob_client` | Logged-in clients for the seeded users. Bob is usually the attacker. |
| `JUNE = date(2026, 6, 15)` | Default transaction date |

The `add_*` helpers go through the services, so test data passes the same validation as real input. When a test needs to show that the **database** rejects something, it uses the `make_*` helpers or `db.session.add(...)` directly.

## Module map

| Module | Subsystem | Wiki page |
|---|---|---|
| `test_models.py` | Constraints, hashing, relationships, budget month normalisation | [Data Model and Schema](../architecture/data-model.md) |
| `test_config.py` | URL escaping and masking, missing secrets, config selection, cookie flags | [Setup, Configuration and Database Operations](../operations/setup-and-configuration.md) |
| `test_auth.py`, `test_access_control.py` | Registration, login, logout, redirects, CSRF, headers, cookies | [Authentication and Sessions](../security/authentication.md) |
| `test_authz.py` | Login required on every protected route, cross-user 404s, CSRF on writes | [Access Control, Data Isolation and Hardening](../security/access-control-and-hardening.md) |
| `test_validation.py`, `test_currency.py` | Money, date and text rules; currency formatting; UI and accessibility regression guards | [Money, Validation and Currency Display](../concepts/money-and-validation.md), [Templates, UI and Client Scripts](../frontend/templates-and-ui.md) |
| `test_balances.py`, `test_accounts_categories.py` | Derived balances, archiving, account and category rules | [Accounts and Derived Balances](../domain/accounts-and-balances.md), [Transactions and Categories](../domain/transactions-and-categories.md) |
| `test_transactions.py` | Transaction CRUD, search, filters, sorting, pagination | [Transactions and Categories](../domain/transactions-and-categories.md) |
| `test_transfers.py` | Transfers, atomicity, log redaction, database checks, delete-time locking | [Transfers Between Accounts](../domain/transfers.md) |
| `test_budget_service.py`, `test_budget_pages.py` | Budget maths, status boundaries, copying, pages, dashboard card | [Monthly Category Budgets](../domain/budgets.md) |
| `test_periods.py`, `test_analytics_service.py`, `test_dashboard.py`, `test_analytics_page.py` | Calendar helpers, aggregates, dashboard, year analytics, chart payloads | [Dashboard and Analytics](../reporting/analytics-and-dashboard.md) |
| `test_reports.py` | Report filters, CSV export, formula injection | [Reports and CSV Export](../reporting/reports-and-csv-export.md) |

## Patterns worth reusing

- **Coverage from the URL map.** `test_every_phase3_route_requires_login` iterates `app.url_map`. For every rule on the blueprints listed in `PROTECTED_BLUEPRINTS`, it calls each method anonymously and expects a 302 to `/auth/login`. `<int:...>` arguments are replaced with `1`. A new route on an existing protected blueprint is covered with no test change. A **new** blueprint has to be added to `PROTECTED_BLUEPRINTS`.
- **The `world` fixture** in `test_authz.py` gives Alice one of everything (accounts, a transaction, a transfer, a custom category) with secret descriptions. Bob then tries every GET and POST against those ids and must get 404s, and no secret string may appear in his pages.
- **Database-level checks with the app bypassed.** These tests insert invalid rows directly and expect `IntegrityError`: cross-user references, same-account transfers, non-positive amounts and duplicate budgets.
- **Failure injection.** Tests monkeypatch `db.session.commit` to raise and assert that nothing was half-written and that `caplog` contains no sensitive values (`test_transfers.py`).
- **Simulating a concurrent writer.** To mimic another request changing a row, a test can load the object into the session and then run a raw `text("UPDATE …")`. The row changes but the cached ORM object does not, which is what a concurrent request looks like to this session. `test_delete_rechecks_archived_state_under_the_lock` uses this to prove that `delete_transfer` reads the archived flag under its lock rather than from the cached `Account`.
- **Checking SQL that SQLite would drop.** When behaviour depends on a MySQL-only clause, spy on `db.session.execute` with `monkeypatch`, compile each captured statement with `sqlalchemy.dialects.mysql.dialect()` and `literal_binds`, and assert on the SQL text. `test_delete_locks_both_accounts_in_id_order` does this to check the `FOR UPDATE` select's ids and `ORDER BY`.
- **Exact boundaries.** Decimal edge cases are parametrised, for example budget status at 79.99, 80.00, 100.00 and 100.01, or amounts like `1.005` and `NaN`.
- **Regression guards that scan source.** `test_currency.py` reads every template and Python file to forbid hard-coded currency symbols, and checks one CSS override directly.
- **Fixed dates.** Most data uses fixed 2026 dates. Code that depends on "today" takes an optional `today=` argument (`build_dashboard`, `parse_month`, `year_choices`, `recent_transactions`), so tests can pin it.

## What SQLite cannot prove

The tests run on SQLite, but production runs on MySQL 8. Some behaviour differs:

- **`SELECT … FOR UPDATE`** in `create_transfer` and `delete_transfer` (through `_lock_accounts`) compiles but does not lock on SQLite, so no test can show one request blocking another. Concurrency safety is a MySQL/InnoDB property. The tests cover what they can: the statement MySQL would receive, and that the archived check uses the row re-read under the lock.
- **Case-insensitive uniqueness** for names and emails is enforced in the services with `lower()`. MySQL's `utf8mb4_0900_ai_ci` collation also makes the unique indexes case-insensitive, while SQLite's are case-sensitive.
- **`ONLY_FULL_GROUP_BY`** and **MySQL error 1451** on ordered deletes only show up on MySQL.

The README says behaviour that depends on MySQL itself (composite FKs, `CHECK` constraints, grouped aggregates under `ONLY_FULL_GROUP_BY`) was also verified against a real MySQL 8 server. Repeat that check manually when you change the schema or aggregation queries.
