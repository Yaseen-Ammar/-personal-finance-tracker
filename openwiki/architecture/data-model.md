---
type: architecture
title: Data Model and Schema
description: The six SQLAlchemy tables behind Ledgerly (users, accounts, categories, transactions, transfers, budgets), how composite foreign keys enforce per-user ownership in MySQL, money and enum column types, delete semantics, and how the two Alembic revisions built the schema.
tags: [data-model, schema, sqlalchemy, mysql, alembic, migrations]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-fadd874fd8c4ceeb8d1457b7
    resource: repo://app/extensions.py
  - id: openwiki-source-5bd7860af538c47c8eef7cc1
    resource: repo://app/models/account.py
  - id: openwiki-source-41b22ad6e06be71cf5093832
    resource: repo://app/models/base.py
  - id: openwiki-source-fd380ed5ba1cc20ff4bc779a
    resource: repo://app/models/budget.py
  - id: openwiki-source-6510c78caf78467b12c3283d
    resource: repo://app/models/category.py
  - id: openwiki-source-bee78acf2e89726c29ae977c
    resource: repo://app/models/transaction.py
  - id: openwiki-source-c6bda3e537abd65962f806d8
    resource: repo://app/models/transfer.py
  - id: openwiki-source-b15397e6e58a02c3284e813c
    resource: repo://app/models/user.py
  - id: openwiki-source-f1dec2d3e0b19106c753ffd1
    resource: repo://migrations/versions/16f1cfcd2c8b_initial_schema.py
  - id: openwiki-source-cbb951185c61ec157aad3bc9
    resource: repo://migrations/versions/62f4040d4ad5_phase_3_transfers_archive_default_.py
  - id: openwiki-source-d3c9c57e1b60bfc378d0ee28
    resource: repo://tests/test_models.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Data Model and Schema

Ledgerly stores everything in six tables, declared as SQLAlchemy 2.0 typed models under `app/models/` and created by two Alembic revisions under `migrations/versions/`. Importing `app.models` registers every table on `db.metadata`. `create_app` imports it before `migrate.init_app` so that both the ORM and Alembic autogenerate can see the full schema.

The schema is built around two ideas:

1. **Every row belongs to one user, and the database itself enforces that.** Child tables reference parents through a composite `(user_id, id)` key, so MySQL rejects a row whose account or category belongs to a different user.
2. **Derived numbers are never stored.** There is no balance column and no "spent" column. Balances, period totals and budget usage are computed from the rows. See [Accounts and Derived Balances](../domain/accounts-and-balances.md) and [Dashboard and Analytics](../reporting/analytics-and-dashboard.md).

## Entity overview

```mermaid
erDiagram
    users ||--o{ accounts : owns
    users ||--o{ categories : owns
    users ||--o{ transactions : owns
    users ||--o{ transfers : owns
    users ||--o{ budgets : owns
    accounts ||--o{ transactions : "account_id"
    categories ||--o{ transactions : "category_id"
    accounts ||--o{ transfers : "from_account_id"
    accounts ||--o{ transfers : "to_account_id"
    categories ||--o{ budgets : "category_id"
```

| Table | Model | Purpose | Key constraints |
|---|---|---|---|
| `users` | `User` | Sign-in identity | `email` unique (normalised to lowercase) |
| `accounts` | `Account` | A place money lives (cash, checking, savings, credit card, investment, other) | `(user_id, name)` unique; `(user_id, id)` unique as a composite FK target |
| `categories` | `Category` | Income or expense label | `(user_id, type, name)` unique; `(user_id, id)` unique as a composite FK target |
| `transactions` | `Transaction` | One income or expense entry | Composite FKs to account and category; `amount > 0` |
| `transfers` | `Transfer` | Money moved between two of the user's accounts | Two composite FKs to accounts; `amount > 0`; `from_account_id <> to_account_id` |
| `budgets` | `Budget` | Monthly spending limit for one expense category | `(user_id, category_id, month)` unique; composite FK to category; `amount > 0` |

## Shared column types

`app/models/base.py` defines the types that every money or enum column reuses:

- **`MONEY = Numeric(14, 2)`** is used for every amount and opening balance. It is exact decimal storage (up to 999,999,999,999.99) and never `Float`. Application code does all arithmetic with Python `Decimal` (see [Money, Validation and Currency Display](../concepts/money-and-validation.md)).
- **`FlowType`** (`income` / `expense`) is the direction of both categories and transactions. **`AccountType`** lists the six account kinds.
- **`enum_column()`** stores enums as `VARCHAR(20)` plus a `CHECK` constraint (`native_enum=False, create_constraint=True`), not as native MySQL `ENUM`. Adding a value then needs no `ALTER TABLE ... ENUM`, and SQLite (used in tests) behaves the same. The stored strings are the enum *values* (`values_callable`), not the member names.

## Ownership enforced by composite foreign keys

`accounts` and `categories` each declare a `UniqueConstraint("user_id", "id")`. That is redundant with the primary key, but MySQL requires an index on the referenced columns before they can be the target of a composite foreign key. Child tables then point at `(user_id, <parent>_id)` instead of `<parent>_id` alone:

- `transactions(user_id, account_id) → accounts(user_id, id)` and `transactions(user_id, category_id) → categories(user_id, id)`
- `transfers(user_id, from_account_id)` and `transfers(user_id, to_account_id) → accounts(user_id, id)`
- `budgets(user_id, category_id) → categories(user_id, id)`

Because the child's own `user_id` is part of the key, a transaction owned by user A cannot reference user B's account or category, even if a bug in the application let such a write through. This is the final layer of the isolation model described in [Access Control, Data Isolation and Hardening](../security/access-control-and-hardening.md).

The ORM relationships for these columns use explicit `primaryjoin` / `foreign_keys` on the single id column (for example `Transaction.account_id == Account.id`). SQLAlchemy cannot infer a simple many-to-one from a composite FK whose `user_id` column is shared with the separate `users` FK.

## Integrity checks in the database

- `transactions`, `transfers` and `budgets` all have `CHECK (amount > 0)`. A transaction's stored amount is always positive, and `type` carries the direction.
- `transfers` has `CHECK (from_account_id <> to_account_id)`.
- `Budget.month` passes through an `@validates("month")` hook that collapses any date to the first of its month. Combined with the `(user_id, category_id, month)` unique constraint, this makes "June 2026 for Groceries" a single key.
- `User.email` passes through an `@validates("email")` hook that strips and lowercases it. The unique index on `email` is the real guarantee against duplicate sign-ups, as described in [Authentication and Sessions](../security/authentication.md).

## Indexes

`transactions` has three composite indexes: `(user_id, transaction_date)`, `(user_id, account_id)` and `(user_id, category_id)`. `transfers` has `(user_id, transfer_date)`, `(user_id, from_account_id)` and `(user_id, to_account_id)`. These match the access patterns of the services. Every query filters by `user_id` first, then by date range or by account/category (see [Dashboard and Analytics](../reporting/analytics-and-dashboard.md) and [Transactions and Categories](../domain/transactions-and-categories.md)).

## Delete semantics

| Relationship | `ON DELETE` | Consequence |
|---|---|---|
| any table → `users` | `CASCADE` | A user's rows are removed with the user, but see the caveat below |
| `transactions` → accounts/categories | `RESTRICT` | An account or category that still has transactions cannot be deleted |
| `transfers` → accounts | `RESTRICT` | An account that appears in a transfer cannot be deleted |
| `budgets` → categories | `CASCADE` | Deleting a category removes its budgets |

Practical effects:

- **Accounts are archived, not deleted.** There is no delete route for accounts. The `is_archived` flag hides an account and makes it read-only (see [Accounts and Derived Balances](../domain/accounts-and-balances.md)).
- **Category deletion relies on the budget cascade.** `Category.budgets` is declared with `passive_deletes=True` so that SQLAlchemy does not first try to set `budgets.category_id` to `NULL`, which the column forbids. The database cascade removes the budgets instead.
- **User deletion is not offered.** A comment on `User` notes that on MySQL, deleting a user who owns transactions fails with error 1451. InnoDB checks the `RESTRICT` on transactions → accounts/categories before the user-level cascade reaches the transactions. Any future account or user deletion must go through a service that deletes children in order (transactions, budgets, categories, accounts, then the user). The `User` relationships use `cascade="all, delete-orphan", passive_deletes=True`, so the database handles child cleanup instead of SQLAlchemy loading every child row.

## Deterministic constraint names

`app/extensions.py` builds `db` with a `MetaData(naming_convention=...)`:

| Kind | Pattern |
|---|---|
| index | `ix_%(column_0_label)s` |
| unique | `uq_%(table_name)s_%(column_0_name)s` |
| check | `ck_%(table_name)s_%(constraint_name)s` |
| foreign key | `fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s` |
| primary key | `pk_%(table_name)s` |

Without these, MySQL and SQLAlchemy generate unpredictable names, which makes later `drop_constraint` / `alter` migrations fragile. Composite constraints that the convention would name ambiguously (for example `uq_accounts_user_id_id` and `fk_transactions_account_owner`) are named explicitly in each model's `__table_args__`. A `CheckConstraint(..., name="amount_positive")` on `transactions` becomes `ck_transactions_amount_positive` in the migration.

## Schema history (Alembic)

Migrations are managed through Flask-Migrate. `migrations/env.py` is the standard Flask-Migrate template. It reads the engine from the running app and, during `--autogenerate`, drops empty revisions. There are two linear revisions:

1. **`16f1cfcd2c8b` (initial schema)** creates `users`, `accounts`, `categories`, `budgets` and `transactions` with all the composite keys, checks and indexes above. The `budgets` table is already part of this first revision, even though the budgets feature shipped later (phase 5).
2. **`62f4040d4ad5` (phase 3)** creates `transfers` with its indexes. It also adds `accounts.is_archived` and `categories.is_default` (both `NOT NULL`, server default `false`), then backfills default categories for every existing user.

The backfill (`_backfill_default_categories`) deliberately **copies** the default category names into the migration instead of importing them from `app.services.category_service`, so the migration still works if the app's list changes later. It is insert-only and idempotent: a category the user already has (same type, case-insensitive name) is left alone. It is skipped in offline `--sql` mode. New users get the same defaults at registration through `seed_default_categories` (see [Transactions and Categories](../domain/transactions-and-categories.md)).

To apply migrations, run `flask db upgrade`. See [Setup, Configuration and Database Operations](../operations/setup-and-configuration.md).

## Tests that pin the schema

`tests/test_models.py` checks constraint behaviour directly against the ORM on SQLite, with foreign keys turned on by a `PRAGMA` in `tests/conftest.py`. It covers:

- an account name unique per user but reusable across users;
- the same category name allowed for different types;
- exact decimal round-trips and rejection of non-positive amounts;
- cross-user account/category references failing with `IntegrityError`;
- `RESTRICT` blocking deletion of an account that has transactions;
- budget month normalisation and uniqueness;
- budgets rejecting another user's category.

The README notes that MySQL-specific behaviour (composite foreign keys, `CHECK` constraints, `ONLY_FULL_GROUP_BY`) was also verified against a real MySQL 8 server. See [Test Suite and Testing Procedures](../testing/test-suite.md).
