---
type: operations
title: Setup, Configuration and Database Operations
description: How to configure and run Ledgerly. Covers the .env variables, the development, production and testing config classes and how create_app picks one, safe MySQL URL construction, start-up failures for missing secrets or bad currency, the check_db connectivity script, Alembic migrations through Flask-Migrate, production cookie requirements and known limitations.
tags: [operations, configuration, environment, mysql, migrations, deployment]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-ea70eb6c045047448e446296
    resource: repo://.gitignore
  - id: openwiki-source-8c81b1b875c9c2d42285e6f0
    resource: repo://app/__init__.py
  - id: openwiki-source-bbbb757758dc109f3a4477fc
    resource: repo://config.py
  - id: openwiki-source-a41ded727f97fd17b9db4917
    resource: repo://migrations/env.py
  - id: openwiki-source-7017e216c55f5973f65b7050
    resource: repo://scripts/check_db.py
  - id: openwiki-source-81af13fa7982f0b3becf1286
    resource: repo://tests/test_config.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Setup, Configuration and Database Operations

Ledgerly targets **Python 3.12+**, **MySQL 8.0** (through PyMySQL) and the Flask 3 stack pinned in `requirements.txt`. Everything sensitive comes from environment variables. `config.py` loads a local `.env` with `python-dotenv` at import time (`load_dotenv(BASE_DIR / ".env")`). That file is git-ignored, and `.env.example` holds only placeholders.

## Environment variables

| Variable | Required | Default | Used for |
|---|---|---|---|
| `SECRET_KEY` | yes (non-testing) | none | Signs session and remember cookies and CSRF tokens. Generate one with `python -c "import secrets; print(secrets.token_hex(32))"`. |
| `MYSQL_USER` | yes | none | Database user |
| `MYSQL_PASSWORD` | yes | none | Database password (special characters are allowed and escaped automatically) |
| `MYSQL_DATABASE` | yes | none (`.env.example` uses `personal_finance_tracker`) | Schema name |
| `MYSQL_HOST` | no | `localhost` | |
| `MYSQL_PORT` | no | `3306` | |
| `FLASK_ENV` | no | `development` | Chooses the config class (see below) |
| `FLASK_APP` | for the CLI | `.env.example` sets `wsgi.py` | `flask run`, `flask db ...` |
| `CURRENCY_CODE` | no | `USD` | ISO 4217 display currency |
| `CURRENCY_LOCALE` | no | `en_US` | Number format (`en_GB`, `de_DE`, ...) |

`_require(name)` treats a missing **or blank** value as missing and raises `ConfigError("Missing required environment variable X. Copy .env.example to .env and fill it in.")`. These checks run inside `create_app`, not at import, so importing `config` never fails. Building an app without the variables fails immediately with that message.

## Config classes

`config.py` defines `BaseConfig` and three subclasses, registered in `CONFIGS`:

| Setting | Base / Development | Production | Testing |
|---|---|---|---|
| `DEBUG` | `True` (Development) | `False` | (not set) |
| `SESSION_COOKIE_SECURE`, `REMEMBER_COOKIE_SECURE` | `False` (so http://localhost works) | `True` (**requires HTTPS**) | `False` |
| `SESSION_COOKIE_HTTPONLY`, `REMEMBER_COOKIE_HTTPONLY` | `True` | `True` | `True` |
| `SESSION_COOKIE_SAMESITE`, `REMEMBER_COOKIE_SAMESITE` | `Lax` | `Lax` | `Lax` |
| `WTF_CSRF_ENABLED` | `True` | `True` | `False` (tests enable it on demand) |
| `PASSWORD_HASH_METHOD` | `scrypt` | `scrypt` | `pbkdf2:sha256:1000` (fast; tests only) |
| `SQLALCHEMY_ENGINE_OPTIONS` | `pool_pre_ping=True`, `pool_recycle=280` | same | same |
| Database | `build_database_url()` | `build_database_url()` | `sqlite:///:memory:` |
| Currency | from env | from env | fixed `USD` / `en_US` |

The engine options exist for MySQL. `pool_pre_ping` drops dead connections without the user noticing, and recycling at 280 s keeps connections younger than MySQL's `wait_timeout`.

`create_app(config_name=None)` uses its argument first, then `FLASK_ENV`, then `"development"`. An unknown name raises `ValueError`. **A deployment must set `FLASK_ENV=production`.** Otherwise it runs the development config with `DEBUG=True` and non-secure cookies. `python wsgi.py` calls `app.run()`, which turns on the reloader and debugger when `DEBUG` is true. See [Application Architecture](../architecture/overview.md) for the rest of the factory.

## Safe database URL

`build_database_url()` returns a `sqlalchemy.engine.URL` object built with `URL.create("mysql+pymysql", ..., query={"charset": "utf8mb4"})`, not an f-string. This has two effects:

- reserved characters in the password (`@ : / #` ...) are escaped correctly;
- the URL's `repr` masks the password as `***`, so it doesn't leak into logs or tracebacks.

`tests/test_config.py` checks both, using a password of `p@ss:/word#1`.

The README recommends creating the database as `CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci`.

## Start-up validation

`create_app` also validates `CURRENCY_CODE` and `CURRENCY_LOCALE` with Babel. An invalid value raises `ConfigError` and the app does not start. Currency is presentation-only: stored amounts are exact decimals, so it can change at any time without a migration. See [Money, Validation and Currency Display](../concepts/money-and-validation.md).

## Checking the connection

```powershell
python -m scripts.check_db
```

`scripts/check_db.py` builds the **development** app and runs `SELECT VERSION(), DATABASE(), @@character_set_database`. It prints `OK  MySQL <version> | database=<db> | charset=<cs>` and exits with:

- `0` on success;
- `2` on a `ConfigError` (missing variables or bad currency);
- `1` on a connection error.

On failure it prints only the driver's short message (`exc.orig`), never the URL or password.

## Migrations

Flask-Migrate (Alembic) owns schema changes. The `migrations/` folder is the standard Flask-Migrate template: `env.py` reads the engine and metadata from the running app.

```powershell
flask db upgrade                     # apply all revisions (first run creates every table)
flask db migrate -m "describe change"  # autogenerate after editing models; empty diffs are skipped
flask db downgrade                   # step back one revision
```

The two existing revisions and the default-category backfill are described in [Data Model and Schema](../architecture/data-model.md). When writing new migrations:

- Constraint names are deterministic (`NAMING_CONVENTION` in `app/extensions.py`), so `drop_constraint` and `alter` operations can refer to them by name.
- Migrations that seed data should embed their own copy of any constants, as `62f4040d4ad5` does, rather than import from `app`.
- `app.models` must import any new model module. Otherwise autogenerate won't see it.

Tests don't use migrations. The fixture calls `db.create_all()` on in-memory SQLite (see [Test Suite and Testing Procedures](../testing/test-suite.md)).

## First run (summary)

1. `python -m venv .venv`, activate it, then `pip install -r requirements.txt`.
2. Create the MySQL database (utf8mb4).
3. Copy `.env.example` to `.env` and fill in `SECRET_KEY` and the MySQL credentials.
4. Run `python -m scripts.check_db`.
5. Run `flask db upgrade`, then `flask run` (add `--debug` while developing).
6. Open <http://127.0.0.1:5000>, register, and create a first account.

## Data protection notes

- `.gitignore` excludes `.env*` (except `.env.example`), keys and certificates, and **database dumps** (`*.sql`, `*.dump`, `*.bak` ...), because these contain real financial data.
- Database errors raised during writes are logged by exception class only (`services.common.commit`). See [Access Control, Data Isolation and Hardening](../security/access-control-and-hardening.md).

## Known limitations (from the README roadmap)

- Login rate limiting and a custom 500 page are planned for phase 6 and are not implemented. Only a 404 handler exists.
- Charts need internet access because Chart.js comes from a CDN.
- Transfers can't be edited, and accounts and users can't be deleted (see [Data Model and Schema](../architecture/data-model.md) for why deletion needs an ordered service).
- The README's status note still says budgets are "the next phase", but the roadmap marks phase 5 (budgets) complete and the code ships it (see [Monthly Category Budgets](../domain/budgets.md)).
