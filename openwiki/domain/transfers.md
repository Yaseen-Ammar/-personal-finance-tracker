---
type: domain
title: Transfers Between Accounts
description: How Ledgerly moves money between a user's own accounts. Each transfer is a single row outside the transactions table, so it is never half-applied and never counted as income or expense. Creating and deleting a transfer both lock the two accounts in id order and re-read their archived state under the lock, transfers can be deleted but not edited, and database constraints back up the rules.
tags: [transfers, accounts, locking, concurrency, domain]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-03T07:06:43.479Z
sources:
  - id: openwiki-source-c6bda3e537abd65962f806d8
    resource: repo://app/models/transfer.py
  - id: openwiki-source-89d2afaca9e68e72c5b6495c
    resource: repo://app/services/account_service.py
  - id: openwiki-source-e2b5d0bf76ddd6cff6cdf773
    resource: repo://app/services/common.py
  - id: openwiki-source-dbadad37769c11d8e417d567
    resource: repo://app/services/transfer_service.py
  - id: openwiki-source-7e93da13d1c98365350bebaf
    resource: repo://app/transfers/forms.py
  - id: openwiki-source-b645f1f0f44615bb274da30f
    resource: repo://app/transfers/routes.py
  - id: openwiki-source-6c1e992f86266c5061b1f98c
    resource: repo://tests/test_balances.py
  - id: openwiki-source-2da112f119cbca7638e113f2
    resource: repo://tests/test_report_facts.py
  - id: openwiki-source-38499cf88f4803fa3d994d8c
    resource: repo://tests/test_transfers.py
generated: { by: "claude-code", at: "2026-12-03T07:06:43.479Z" }
---

# Transfers Between Accounts

A **transfer** moves money from one of a user's accounts to another, for example checking → savings. It is implemented in `app/services/transfer_service.py`, `app/models/transfer.py` and `app/transfers/` (routes and forms).

## Design: one row, outside `transactions`

A transfer is a **single row** in its own `transfers` table, with `from_account_id`, `to_account_id`, `amount`, `transfer_date` and `description`. When balances are computed, that one row subtracts from the source account and adds to the destination (see [Accounts and Derived Balances](accounts-and-balances.md)). This design has two consequences:

- **It can never be half-applied.** There is no second "leg" row that could fail to save, so both balances change together or neither does.
- **It is never income or expense.** Income, expenses, savings rate, category spending and budget usage are all computed from the `transactions` table only (see [Dashboard and Analytics](../reporting/analytics-and-dashboard.md) and [Monthly Category Budgets](budgets.md)). Moving money between your own accounts therefore cannot inflate either side, and it leaves the total balance unchanged.

## Database guarantees

`Transfer.__table_args__` (and migration `62f4040d4ad5`) declare:

- two composite foreign keys, `(user_id, from_account_id)` and `(user_id, to_account_id)` → `accounts(user_id, id)` with `ON DELETE RESTRICT`. **Both accounts must belong to the transfer's owner**, and an account that appears in a transfer cannot be deleted;
- `CHECK (amount > 0)`;
- `CHECK (from_account_id <> to_account_id)`;
- indexes on `(user_id, transfer_date)`, `(user_id, from_account_id)` and `(user_id, to_account_id)`.

`tests/test_transfers.py` bypasses the service and inserts rows directly to prove that the database alone rejects a same-account transfer and a cross-user transfer. See [Data Model and Schema](../architecture/data-model.md).

## Locking the two accounts

Both write operations start by calling the private helper `_lock_accounts(user_id, account_ids)`. It runs one statement:

```
SELECT … FROM accounts
WHERE id IN (a, b) AND user_id = :me
ORDER BY id
FOR UPDATE
```

and returns the rows it finds as a dict keyed by account id. Three details matter:

- **Id order.** The ids are sorted and the rows are locked in id order, so two concurrent requests on the same pair of accounts take the locks in the same order and can't deadlock.
- **Owner filter.** The `user_id` condition means an id the user doesn't own simply doesn't come back. The helper never returns another user's account.
- **Fresh values (`populate_existing`).** The statement uses the `populate_existing` execution option, so SQLAlchemy overwrites any `Account` already loaded in this session with the values read under the lock. Without it, an account loaded earlier in the request (for example through `transfer.from_account`) would keep a stale `is_archived` from before the lock, and the archived check could pass even though another request had just archived the account.

`FOR UPDATE` takes effect on MySQL/InnoDB. On the SQLite test database it compiles but does not lock, so the blocking itself is only exercised against MySQL. The tests check the SQL that MySQL would receive instead (see [Tests](#tests)).

## Creating a transfer

`create_transfer(user_id, TransferInput)` runs these steps:

1. Reject `from == to` ("Choose two different accounts for a transfer.").
2. Validate the amount (`validate_amount`, error label "Transfer amount"), the date and the description (at most 255 characters). See [Money, Validation and Currency Display](../concepts/money-and-validation.md).
3. **Lock both account rows** with `_lock_accounts`. The lock stops a concurrent request from archiving either account between the checks and the commit.
4. If fewer than two rows come back, roll back and raise "Please choose valid accounts." A missing id means the account doesn't exist **or** belongs to someone else, and the message doesn't say which.
5. If either account is archived, roll back and raise "'X' is archived. Restore it first."
6. Insert the row and `commit("creating a transfer")`. On a database error, `commit()` rolls back, logs only the exception class, and raises a generic `ServiceError`. Tests check that a failed commit leaves no partial transfer and that the logs contain no amounts or descriptions.

## Deleting, not editing

Transfers have **no edit operation**. To correct one, delete it and record it again. The README lists this as a known limitation.

`delete_transfer(user_id, transfer_id)` runs these steps:

1. Load the row with `get_owned_or_404`, so another user's transfer returns 404.
2. **Lock both account rows** with `_lock_accounts`, exactly as creation does.
3. If **either** locked account is archived, roll back (releasing the locks) and raise "Restore the archived account before deleting this transfer." This keeps archived accounts read-only.
4. Otherwise delete the row and `commit("deleting a transfer")`. Both balances revert at once because they are derived.

The archived check reads the rows returned under the lock, not the `transfer.from_account` / `transfer.to_account` relationships. An earlier version checked the relationships without a lock, so a concurrent archive could slip in between the check and the commit, and a cached `Account` could hide an archive that had already happened. Locking first, with `populate_existing`, closes both gaps.

## Yearly totals per route

`transfer_totals(user_id, start, end)` is a read-only summary used by the optional AI yearly report (its facts table and the accounts analyst's tools; see [AI Yearly Report: Deep Agent, Tools and Limits](../ai/yearly-report-agent.md)). It groups the user's transfers dated `start` to `end` (inclusive) by `(from_account_id, to_account_id)` with `COUNT` and `SUM`, and returns frozen `TransferRoute(from_account, to_account, count, total)` values with account **names** and totals quantised to cents, **largest total first** (ties by from and to name, case-insensitively).

- Every query is filtered by `user_id`, so another user's transfers and account names never appear.
- Archived accounts are included, so a past year's figures don't change when an account is archived later.
- It never touches balances and takes no lock: it is a plain aggregate, like the analytics queries.

## Routes and form

| Route | Method | Behaviour |
|---|---|---|
| `/transfers/` | GET | Paginated list (15 per page, newest first by date then id), with both accounts eager-loaded |
| `/transfers/new` | GET/POST | Requires **at least two active accounts**, otherwise redirects to `/accounts/` with an info flash. Preselects the first two accounts as from/to and today as the date, so the default form is already valid. |
| `/transfers/<id>/delete` | POST | Through the confirmation modal |

`TransferForm.for_user` offers only the user's **active** accounts for both selects. `validate_to_account_id` gives an inline "Choose two different accounts." error. The service then repeats the same-account, ownership and archived checks under the row lock, so the form is a convenience and not the guard.

## Tests

`tests/test_transfers.py` covers:

- consistent updates to both balances, and deletion restoring them;
- rendering, preselection, and the two-account requirement;
- same-account, bad-amount and bad-date rejection through both HTTP and the service;
- cross-user rejection;
- archived accounts on either side;
- atomicity when a commit fails, and log redaction;
- the database-level checks with the app bypassed;
- pagination order, and owner-only deletion;
- **delete versus a concurrent archive** (`test_delete_rechecks_archived_state_under_the_lock`, run once for each side). The test loads the transfer's accounts into the session, then archives one with a raw `UPDATE accounts SET is_archived = 1`. That changes the row without touching the cached `Account` objects, which is what a concurrent request looks like to the ORM. `delete_transfer` must still refuse, so the check has to use the row read under the lock;
- **the lock statement itself** (`test_delete_locks_both_accounts_in_id_order`). Because SQLite drops `FOR UPDATE`, the test spies on `db.session.execute`, compiles each captured statement with the MySQL dialect, and asserts there is exactly one `FOR UPDATE` select on `accounts` that covers both account ids and orders by `accounts.id`.

`tests/test_balances.py` checks that transfers never appear as income or expense and that the total across accounts stays the same.

`tests/test_report_facts.py` covers `transfer_totals`: grouping by route within the dates (a December transfer of the previous year is left out), each user seeing only their own routes, and largest-first ordering.
