---
type: testing
title: Test Suite and Testing Procedures
description: How the Ledgerly pytest suite runs and how to extend it. Covers the in-memory SQLite testing config, foreign-key enforcement, per-request app contexts, the CSRF-enabled client, the data helpers and Alice/Bob fixtures, which test module covers which subsystem, URL-map-driven auth coverage, and what SQLite cannot verify compared with MySQL.
tags: [testing, pytest, fixtures, sqlite, coverage, tdd]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-03T07:06:43.479Z
sources:
  - id: openwiki-source-dbadad37769c11d8e417d567
    resource: repo://app/services/transfer_service.py
  - id: openwiki-source-bbbb757758dc109f3a4477fc
    resource: repo://config.py
  - id: openwiki-source-e44eab9a26f9187df819fc2a
    resource: repo://pytest.ini
  - id: openwiki-source-f0a6e7dc03522b2682f88655
    resource: repo://tests/conftest.py
  - id: openwiki-source-820ae1b300a7ed3c302c7c26
    resource: repo://tests/fake_chat_model.py
  - id: openwiki-source-efc5d5fe7aeac7ef5830a068
    resource: repo://tests/report_data.py
  - id: openwiki-source-432d272d0b34ec9891c84547
    resource: repo://tests/test_assistant_availability.py
  - id: openwiki-source-21ecf3e281468270136160b2
    resource: repo://tests/test_assistant_chat.py
  - id: openwiki-source-964f2b3bd867779c1c959041
    resource: repo://tests/test_authz.py
  - id: openwiki-source-2f74272e528f0a11f1d9d32c
    resource: repo://tests/test_budget_review_graph.py
  - id: openwiki-source-a236ec4614f3963ba572b690
    resource: repo://tests/test_report_agent.py
  - id: openwiki-source-7d4a16d104b7d9953f7149e1
    resource: repo://tests/test_report_pages.py
  - id: openwiki-source-38499cf88f4803fa3d994d8c
    resource: repo://tests/test_transfers.py
generated: { by: "claude-code", at: "2026-12-03T07:06:43.479Z" }
---

# Test Suite and Testing Procedures

The suite is plain **pytest** under `tests/`. `pytest.ini` sets `testpaths = tests` and `pythonpath = .`, so `app` and `config` import without installing the package. In this checkout `pytest --collect-only` reports **1005 collected tests**; the README states 800+ and about 98% coverage. The suite needs no MySQL server, no `.env` file, no API key and no network: the AI tests use fake chat models.

## Running

```powershell
pytest                                                   # full suite
pytest tests/test_transfers.py -q                        # one subsystem
pytest -k "budget and status"                            # by keyword
pytest --cov=app --cov=config --cov-report=term-missing  # with coverage (pytest-cov)
```

The AI test modules that need LangChain, LangGraph or deepagents start with `pytest.importorskip(...)`. With only `requirements.txt` installed they are **skipped**, not failed, and the rest of the suite still runs. Install `requirements-ai.txt` as well to run them. With the AI packages and `--cov`, the full suite took over ten minutes in this checkout, so run single modules while iterating.

## How the test app is built

### Config

`create_app("testing")` selects `TestingConfig` (see [Setup, Configuration and Database Operations](../operations/setup-and-configuration.md)):

- `SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"`, so each app gets a fresh, private database;
- a fixed `SECRET_KEY`, so no environment variables are needed;
- `WTF_CSRF_ENABLED = False`, so ordinary tests can post forms without tokens;
- `PASSWORD_HASH_METHOD = "pbkdf2:sha256:1000"`, cheap so the suite runs in seconds;
- `CURRENCY_CODE = "USD"` and `CURRENCY_LOCALE = "en_US"`, pinned so a developer's `.env` can't change the expected output;
- `AI_MODEL = ""`, so a real model is never reached whatever `.env` says. AI tests switch a feature on by setting `ASSISTANT_ENABLED` / `REPORT_ENABLED` on the test app and patching the model loader to return a fake model.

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
| `test_assistant_availability.py`, `test_assistant_errors.py` | AI feature flags, login before the flag, CSRF, the no-AI-packages subprocess check, error mapping and retry-after parsing | [Optional AI Features: Gating and Shared Rules](../ai/overview.md) |
| `test_assistant_chat.py`, `test_assistant_tools.py` | The assistant end to end with a scripted model, and each read-only tool | [AI Assistant](../ai/assistant.md) |
| `test_budget_review_data.py`, `test_budget_review_graph.py`, `test_budget_review_pages.py` | Gathering and validating proposals, the interrupt graph, the approval form | [AI Budget Review](../ai/budget-review.md) |
| `test_report_facts.py`, `test_report_agent.py`, `test_report_errors.py` | Facts, text cleaning, unverified amounts, the deep agent's structure, caps and 429 retries | [Yearly Report Agent](../ai/yearly-report-agent.md) |
| `test_report_jobs.py`, `test_report_pages.py`, `test_report_render.py` | The in-memory job store, routes, polling, download, safe Markdown | [Yearly Report Jobs and Pages](../ai/yearly-report-jobs-and-pages.md) |

### Shared AI test helpers

- **`fake_chat_model.py`.**
  - `ScriptedChatModel` replays scripted steps: an `AIMessage`, a function of the conversation, or an exception to raise. It records every call and every set of tools bound to it. `bind_tools` accepts anything LangChain passes, including a Pydantic schema from `with_structured_output`.
  - `RoutedChatModel` serves several agents from one model by matching the system prompt's opening "You are the <role> …".
  - `FakeAPIError` and `google_rate_limit()` imitate provider errors, including Google's RetryInfo delay and a `Retry-After` header.
- **Known data for Alice and Bob.**
  - `assistant_data.py` (assistant) and `review_data.py` (budget review) hold records with documented expected figures.
  - `report_data.py` builds a 2026 year for each user. Its isolation helpers match **whole amounts unique to one user** (`ALICE_ONLY_AMOUNTS`, `BOB_ONLY_AMOUNTS`, `amounts_in`, `alices_data_in`, `bobs_data_in`) as well as names. A clash between account names therefore can't hide a real leak, and each test also asserts that the user's own amounts **are** present.
- **No-AI-packages check.** `test_app_works_without_the_ai_packages` runs a script in a fresh interpreter in which importing any AI package fails, with a model and key configured. The script checks that the core pages work, that every AI route is a 404, and that no AI package was imported.

## Patterns worth reusing

- **Coverage from the URL map.** `test_every_phase3_route_requires_login` iterates `app.url_map`. For every rule on the blueprints listed in `PROTECTED_BLUEPRINTS` (the seven core feature blueprints and `assistant`), it calls each method anonymously and expects a 302 to `/auth/login`. `<int:...>` arguments are replaced with `1`. A new route on an existing protected blueprint is covered with no test change. A **new** blueprint has to be added to `PROTECTED_BLUEPRINTS`, or given its own login tests. The budget review and yearly report pages do the latter, checking every route with the feature both on and off.
- **Testing the background thread without waiting.** Report job tests pass a manual or inline executor to `JobStore`, so a test controls when a job runs; one test still uses the real thread pool. The report limits read `clock` and `sleep` from module attributes, so tests step time forward instead of sleeping.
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
