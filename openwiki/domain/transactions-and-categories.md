---
type: domain
title: Transactions and Categories
description: How income and expense transactions are created, edited, deleted and searched. Covers type-to-category matching, archived-account locks, the whitelisted sort and escaped LIKE search pipeline with pagination, and the category rules for seeded immutable defaults, custom categories, and the rename, retype and delete restrictions.
tags: [transactions, categories, search, pagination, default-categories, domain]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-0ca79ab1db8343ed6c80c1a7
    resource: repo://app/auth/utils.py
  - id: openwiki-source-6510c78caf78467b12c3283d
    resource: repo://app/models/category.py
  - id: openwiki-source-89d2afaca9e68e72c5b6495c
    resource: repo://app/services/account_service.py
  - id: openwiki-source-c6c1cfb2f1aed07d865ed6c9
    resource: repo://app/services/auth_service.py
  - id: openwiki-source-7183771176124cf6f3fc44bb
    resource: repo://app/services/category_service.py
  - id: openwiki-source-372ec6a457217b2bd3a1d2ea
    resource: repo://app/services/transaction_service.py
  - id: openwiki-source-1995d9b712a73eafb791179c
    resource: repo://app/static/js/transaction_form.js
  - id: openwiki-source-d636f23be0d4d301bd97c7a8
    resource: repo://app/transactions/forms.py
  - id: openwiki-source-ed999737ca06d5a59d74708e
    resource: repo://app/transactions/routes.py
  - id: openwiki-source-293ea0f7fa7f1aed5e03a865
    resource: repo://tests/test_accounts_categories.py
  - id: openwiki-source-6c1e992f86266c5061b1f98c
    resource: repo://tests/test_balances.py
  - id: openwiki-source-fb7eb62f2d60de4b659e439a
    resource: repo://tests/test_transactions.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Transactions and Categories

A **transaction** is a single income or expense entry against one account and one category. A **category** labels transactions and has a fixed direction (`FlowType.INCOME` or `FlowType.EXPENSE`). Transactions are the only source of income and expense figures in the app; transfers live in a separate table (see [Transfers Between Accounts](transfers.md)). The code lives in:

- `app/services/transaction_service.py` with `app/transactions/` (routes and forms)
- `app/services/category_service.py` with `app/categories/` (routes and forms)
- `app/static/js/transaction_form.js` on the client

## Transactions

### Input and validation

Routes build a frozen `TransactionInput(type, account_id, category_id, amount, transaction_date, description)` through `TransactionForm.to_input()`. `create_transaction` and `update_transaction` both pass it through `_validated(user_id, data)`, which runs these checks in order:

1. `validate_amount(amount)`: strictly positive, at most 2 decimal places, within the `DECIMAL(14,2)` range
2. `validate_date(transaction_date)`: from 2000-01-01 up to one year ahead
3. `clean_text(description, max_len=255)`: optional, no control characters
4. `account_service.get_active_account(user_id, account_id)`: the account must be owned by the user and **not archived**
5. the category must be owned by the user, and **`category.type` must equal the transaction type**. An expense can't be booked to "Salary", and the error tells the user to pick a matching category.

The stored `amount` is always positive. `type` carries the direction, and balance and analytics code applies the sign. The rules behind steps 1–3 are described in [Money, Validation and Currency Display](../concepts/money-and-validation.md).

### Edit and delete locks

`update_transaction` and `delete_transaction` load the row with `get_owned_or_404`, so another user's transaction id returns 404. They then call `_require_editable`, which refuses changes when the transaction's **current** account is archived. Editing also re-validates the new account, so a transaction can't be moved into an archived account or into another user's account. The `transactions.edit` route also redirects with a warning before showing the form if the account is archived. See [Accounts and Derived Balances](accounts-and-balances.md).

Deleting is POST-only and goes through the shared confirmation modal. The delete button sends `next=request.full_path`. After deleting, the route redirects to that path only if `is_safe_redirect` accepts it (a same-site relative path), so the user returns to the same filtered and paged list. Any other value falls back to `/transactions/`.

### Search, filter, sort, paginate

`search_transactions(user_id, filters, page, per_page=15)` builds a single `SELECT` scoped by `user_id`. It eager-loads account and category with `joinedload` to avoid N+1 queries. Each filter in a frozen `TransactionFilters` is applied only when present:

| Filter | Query | Notes |
|---|---|---|
| `q` | `description ILIKE '%…%' ESCAPE '\'` | Truncated to 100 characters. `_escape_like` escapes `\`, `%` and `_`, so the user's text matches literally and can't act as a wildcard. |
| `type` | `type = …` | income or expense |
| `category_id`, `account_id` | equality | archived accounts are selectable here |
| `date_from`, `date_to` | `>=` / `<=` | inclusive |
| `sort` | `SORTS[sort]` | a whitelist of four keys (`date_desc` by default, `date_asc`, `amount_desc`, `amount_asc`). Each maps to fixed `ORDER BY` clauses with `id` as a tie-breaker so paging is stable. An unknown key falls back to the default. |

Pagination uses `db.paginate(..., max_per_page=100, error_out=False)`. A page past the end returns an empty list instead of an error, and `page` is clamped to at least 1.

`TransactionFilterForm` is the GET filter bar. It has no CSRF because it changes nothing, but it is still validated. Its `for_user` method fills the account choices (including archived accounts) and the category choices from the user's own records. `to_filters()` **applies only fields that validated and ignores invalid ones**. A bad query string such as `?category=abc`, an unknown sort, a reversed date range or a crafted page number therefore narrows less instead of returning a 500. The template's `page_url()` helper keeps every active filter in the pagination links.

### Routes

| Route | Method | Behaviour |
|---|---|---|
| `/transactions/` | GET | Filter bar plus paginated results |
| `/transactions/new` | GET/POST | Redirects to `/accounts/new` if the user has no active account. `?type=income` or `expense` preselects the type; the date defaults to today. |
| `/transactions/<id>/edit` | GET/POST | Owned lookup, archived redirect, `update_transaction` |
| `/transactions/<id>/delete` | POST | Deletes, then redirects to a safe `next` |

`TransactionForm.for_user` restricts the account choices to the user's **active** accounts and the category choices to the user's categories. Each category `<option>` carries `data-type="income|expense"`. `transaction_form.js` uses that attribute to hide and disable categories that don't match the selected type, and selects the first matching one if the current choice becomes invalid. The script only makes the form easier to use. The server repeats the type check in `_validated`.

## Categories

### Default categories

At registration, `auth_service.register_user` calls `seed_default_categories(user.id)` in the **same database transaction** as creating the user, so a sign-up either has all its categories or doesn't exist. Every user gets their own copy, with `is_default=True`:

- **Expense:** Groceries, Rent & Housing, Utilities, Transport, Dining Out, Health, Entertainment, Shopping, Education, Other Expense
- **Income:** Salary, Freelance, Investments, Gifts, Other Income

Seeding is idempotent. It skips any `(type, lower(name))` pair the user already has. The phase 3 migration backfilled the same list for users who registered earlier, using a frozen copy of the names (see [Data Model and Schema](../architecture/data-model.md)).

### Rules

| Action | Default category | Custom category |
|---|---|---|
| Create | n/a | Name is required, at most 80 characters, and unique per user **and type** (case-insensitive). The same name may exist once as income and once as expense. |
| Rename | refused ("Default categories can't be edited.") | allowed, with the same uniqueness rule |
| Change type | refused | allowed only while the category has **no transactions and no budgets** |
| Delete | refused | allowed only while it has **no transactions**. Its budgets are removed by the database cascade. |

Defaults are immutable so that reports stay consistent across users and over time. The transaction checks combine with `ON DELETE RESTRICT` on `transactions → categories`, so a category in use can't disappear from history. The budget check exists because budgets only make sense on expense categories (see [Monthly Category Budgets](budgets.md)).

`list_categories(user_id)` returns `CategoryRow(category, transaction_count)`. It orders by type, then defaults first, then name, and counts usage in a single grouped query. The categories page splits the rows into income and expense lists and shows the counts. The edit route redirects away from default categories before showing a form. `/categories/new?type=income|expense` preselects the type.

## Tests

- `tests/test_transactions.py` covers adding income and expenses, type preselection, the redirect when there are no accounts, invalid input creating nothing, wrong-type categories being rejected, HTML in descriptions being escaped, edit and delete (POST-only, balance restored, safe `next`), every filter alone and combined, case-insensitive search, literal wildcards, injection attempts, sorting with a safe fallback, bad query parameters never causing a 500, pagination including filters kept across pages, and per-user search isolation.
- `tests/test_accounts_categories.py` covers seeding at registration, idempotence, the default list, custom category create/rename/delete, duplicates, the same name across types, immutable defaults, in-use categories that can't be deleted or retyped, and the usage counts.
- `tests/test_budget_service.py` covers retype refusal when a category has budgets, and deletion cascading to budgets.
