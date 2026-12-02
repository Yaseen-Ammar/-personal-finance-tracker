---
type: domain
title: Accounts and Derived Balances
description: How Ledgerly accounts work. Balances are computed from the opening balance, transactions and transfers instead of being stored. An account can be archived only at a zero balance, archiving freezes its activity, and only active accounts count toward the total balance.
tags: [accounts, balances, archiving, account-service, domain]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:47:09.626Z
sources:
  - id: openwiki-source-99f4749869ce1414147ecc3e
    resource: repo://app/accounts/routes.py
  - id: openwiki-source-5bd7860af538c47c8eef7cc1
    resource: repo://app/models/account.py
  - id: openwiki-source-89d2afaca9e68e72c5b6495c
    resource: repo://app/services/account_service.py
  - id: openwiki-source-372ec6a457217b2bd3a1d2ea
    resource: repo://app/services/transaction_service.py
  - id: openwiki-source-dbadad37769c11d8e417d567
    resource: repo://app/services/transfer_service.py
  - id: openwiki-source-d636f23be0d4d301bd97c7a8
    resource: repo://app/transactions/forms.py
  - id: openwiki-source-293ea0f7fa7f1aed5e03a865
    resource: repo://tests/test_accounts_categories.py
  - id: openwiki-source-6c1e992f86266c5061b1f98c
    resource: repo://tests/test_balances.py
generated: { by: "claude-code", at: "2026-12-02T12:47:09.626Z" }
---

# Accounts and Derived Balances

An **account** is a place where money lives: cash, checking, savings, credit card, investment or other (`AccountType`). Each account belongs to one user and has a name (unique per user), a type, an **opening balance** and an `is_archived` flag. The logic lives in `app/services/account_service.py`, with thin routes in `app/accounts/routes.py`.

## Balances are derived, never stored

The `accounts` table has no balance column. `account_balances(user_id)` computes the balance of every account the user owns, including archived ones:

```
balance = opening_balance
        + Σ income transactions
        − Σ expense transactions
        − Σ transfers out (from_account_id)
        + Σ transfers in  (to_account_id)
```

The function makes four queries, all filtered by `user_id`:

1. Load `(id, opening_balance)` for each of the user's accounts as the starting `Decimal`.
2. `SUM(amount)` of transactions grouped by `(account_id, type)`. Income is added and expense is subtracted.
3. `SUM(amount)` of transfers grouped by `from_account_id`, which is subtracted.
4. `SUM(amount)` of transfers grouped by `to_account_id`, which is added.

The result is a `{account_id: Decimal}` map quantised to cents. A balance computed from the source rows on every read cannot drift out of sync with them. The cost is one aggregate query per category of movement each time a page needs balances. Transfers change individual balances but never the total across accounts, and they never count as income or expense (see [Transfers Between Accounts](transfers.md)).

`summarize_accounts(user_id, include_archived=False)` pairs each listed account with its balance as `AccountSummary(account, balance)`. It also returns a **total over active (non-archived) accounts only**, even when archived accounts are included in the list. Two pages use it:

- the **Accounts** page (`/accounts/`, add `?archived=1` to also list archived accounts);
- the **Dashboard**, which shows the total balance and the per-account list. The dashboard also uses an empty account list to decide whether to show the onboarding state and budget summary (see [Dashboard and Analytics](../reporting/analytics-and-dashboard.md)).

`list_accounts(user_id, include_archived=False)` returns the user's accounts ordered by case-insensitive name. Forms use it to build select choices, so archived accounts can't be picked for new activity. Filter and report forms pass `include_archived=True`, because archived history remains reportable.

## Creating and editing

`create_account` and `update_account` both run the same checks:

- the name goes through `clean_text` (required, at most 100 characters, no control characters);
- the opening balance goes through `validate_amount(..., allow_negative=True)`. Zero and negative values are allowed, for example a credit card that starts in debt;
- the name must not match another of the user's accounts **case-insensitively** (`func.lower(name)`). The database also has a `(user_id, name)` unique constraint.

Two users may use the same account name. An archived account cannot be edited: the service raises `ServiceError`, and the edit route redirects to the archived list with a warning before showing the form. Changing the opening balance changes the derived balance at once, because nothing is cached.

## Archiving instead of deleting

Accounts are never deleted. Transactions and transfers reference them with `ON DELETE RESTRICT` (see [Data Model and Schema](../architecture/data-model.md)), and deleting would rewrite history. Instead:

- **`archive_account`** succeeds only if the account's computed balance is **exactly zero**. Otherwise it raises `ServiceError` stating how much is left (formatted with the configured currency) and asks the user to transfer or spend it down first. This rule guarantees that archiving never makes the total balance silently shrink. Archiving an account that is already archived does nothing.
- **`restore_account`** clears the flag unconditionally.

While an account is archived it is **read-only**:

| Operation | Behaviour | Enforced in |
|---|---|---|
| New transaction in the account | Rejected: "'X' is archived. Restore it first." | `get_active_account`, called by `transaction_service._validated` |
| Edit or delete one of its transactions | Rejected, and the edit route redirects | `transaction_service._require_editable`, `transactions.edit` route |
| New transfer to or from it | Rejected under a row lock | `transfer_service.create_transfer` |
| Delete a transfer that touches it | Rejected under a row lock | `transfer_service.delete_transfer` |
| Edit the account itself | Rejected | `update_account`, `accounts.edit` route |

Archived accounts drop out of the total balance and out of the choices for new activity. Their **history stays in period reports and analytics**, so a past month's income and expenses never change because an account was archived later. See [Dashboard and Analytics](../reporting/analytics-and-dashboard.md) and [Reports and CSV Export](../reporting/reports-and-csv-export.md).

## Routes

| Route | Method | Action |
|---|---|---|
| `/accounts/` | GET | List with balances and active total; `?archived=1` includes archived |
| `/accounts/new` | GET/POST | `AccountForm` → `create_account` |
| `/accounts/<id>/edit` | GET/POST | Owned lookup, archived redirect, `update_account` |
| `/accounts/<id>/archive` | POST | `archive_account`; errors are flashed |
| `/accounts/<id>/restore` | POST | `restore_account` |

All routes are behind `protected_blueprint`, and record lookups use `get_owned_or_404`, so another user's account id returns 404 (see [Access Control, Data Isolation and Hardening](../security/access-control-and-hardening.md)). Other pages send the user here when accounts are missing:

- `/transactions/new` redirects to `/accounts/new` when the user has no active account;
- `/transfers/new` redirects to `/accounts/` when the user has fewer than two active accounts.

## Tests

- `tests/test_balances.py` covers the balance formula, negative openings, exact decimal sums, transfers that move money without changing the total and without counting as income or expense, per-user isolation, the active-only total, the archive-at-zero rule, and archive freezing plus restore.
- `tests/test_accounts_categories.py` exercises the same rules over HTTP: create, list, invalid input, case-insensitive duplicate names, the same name across users, editing, and archive/restore including a refused archive.
