---
type: domain
title: Monthly Category Budgets
description: How Ledgerly budgets work. Each budget is a monthly spending limit for one expense category. Spending is taken from the same aggregates as the dashboard, status (ok, close to limit at 80%, over) uses exact Decimal comparisons, and the page offers an unbudgeted-spending list, copying last month's budgets, and a dashboard summary card.
tags: [budgets, budget-service, spending, status, domain]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-03T07:06:43.479Z
sources:
  - id: openwiki-source-87edf620fb139e91271d8f5e
    resource: repo://app/budgets/forms.py
  - id: openwiki-source-8b6a92a41bc85792f2d7d746
    resource: repo://app/budgets/routes.py
  - id: openwiki-source-6ff59aed575eade9edcd9b20
    resource: repo://app/main/routes.py
  - id: openwiki-source-8e15406587ebaadbb682b35b
    resource: repo://app/services/budget_service.py
  - id: openwiki-source-1f1059a0fbcb49c40122a5e8
    resource: repo://app/templates/_macros.html
  - id: openwiki-source-9944960930344c6c855e42f8
    resource: repo://app/templates/budgets/index.html
  - id: openwiki-source-ba2988b553bf9d0a6645d55f
    resource: repo://app/templates/main/dashboard.html
  - id: openwiki-source-7ea8f7eb88fca5d65a0abdb1
    resource: repo://tests/test_budget_service.py
generated: { by: "claude-code", at: "2026-12-03T07:06:43.479Z" }
---

# Monthly Category Budgets

A **budget** is a spending limit for **one expense category in one calendar month**. The feature was added in phase 5. The code lives in `app/services/budget_service.py`, `app/budgets/` (routes and forms), `app/models/budget.py`, `app/templates/budgets/` and two macros in `app/templates/_macros.html`.

## Model and invariants

| Rule | Enforced by |
|---|---|
| One budget per user, category and month | `UniqueConstraint(user_id, category_id, month)`, plus a pre-check in `create_budget` that gives a friendly message |
| `month` is always the 1st | `@validates("month")` on `Budget` collapses any date to day 1; services also pass `Month.first` |
| Limit is positive | `validate_amount` in the service and `CHECK (amount > 0)` in the database |
| Category belongs to the same user | Composite FK `(user_id, category_id) → categories(user_id, id)` |
| Category is an **expense** category | `create_budget` (service) and `BudgetCreateForm.for_user` choices (form) |
| Month is in the supported range | `_check_month`: year between `MIN_DATE.year` (2000) and next year |

Deleting a category deletes its budgets through the database cascade. Changing a custom category's type is refused while it has budgets, because a budget only makes sense on an expense category (`category_service.update_category`). See [Transactions and Categories](transactions-and-categories.md) and [Data Model and Schema](../architecture/data-model.md).

## Where "spent" comes from

`summarize(user_id, month)` does not run its own spending query. It calls `analytics_service.category_totals(user_id, FlowType.EXPENSE, month.first, month.last)`, the same function the dashboard's spending-by-category chart uses. Budgets therefore inherit the analytics definitions (see [Dashboard and Analytics](../reporting/analytics-and-dashboard.md)):

- only rows in `transactions` count, so **transfers are never spending**;
- history from **archived accounts still counts**, so archiving an account doesn't change a past month's budget usage;
- only that month, that category, and expense rows count.

## `BudgetLine`: one budget's figures

`BudgetLine(budget, category, spent)` derives every figure from `limit = budget.amount` and `spent`:

| Property | Definition |
|---|---|
| `remaining` | `limit − spent`, quantised to cents (negative when over) |
| `over_by` | `max(−remaining, 0)` |
| `percent` | `spent / limit × 100`, quantised to 0.1 with **`ROUND_DOWN`**, so 99.96% displays as 99.9% and never as "100.0%" while still under the limit |
| `bar_width` | `min(percent, 100)`, so the progress bar is capped and the label shows the real percentage |
| `status` | `OVER` if `spent > limit`; otherwise `WARNING` if `spent × 100 >= limit × 80`; otherwise `OK` |

The status compares exact `Decimal` values, never a rounded percentage. Spending exactly the limit counts as `WARNING`, not `OVER`. One cent more is `OVER`. Three 0.10 expenses against a 0.30 limit is exactly at the limit, so float error can't flip the status. `tests/test_budget_service.py::test_status_boundaries` pins each boundary: 79.99 → ok, 80.00 → warning, 100.00 → warning, 100.01 → over.

## `BudgetSummary`: the month view

`summarize(user_id, month)` returns a `BudgetSummary`:

- **`lines`**: one `BudgetLine` per budget in the month, **most at risk first**. They sort by status severity (over, then warning, then ok), then by percentage used (descending), then by category name.
- **`unbudgeted`**: expense categories with spending this month but no budget, as `CategorySpend` rows, largest first.
- **`has_previous`**: whether the previous month has any budgets. The empty state uses it to choose its wording.
- **`copyable_count`**: how many of last month's budgeted categories have no budget yet this month. The "copy" button only appears when this is non-zero.
- Derived totals:
  - `total_budgeted`;
  - `total_spent`, which counts budgeted categories only so the comparison is like with like;
  - `remaining`, which can go negative;
  - `percent_spent`, rounded down, or `None` when nothing is budgeted;
  - `over_count`, `warning_count` and `unbudgeted_total`.

`available_categories(user_id, month)` lists the user's expense categories that have no budget yet in that month. It feeds the create form's choices, and `/budgets/new` uses it to decide whether there is anything left to budget.

## Writing budgets

- **`create_budget(user_id, month, category_id, amount)`** checks the month range and validates the amount. It then checks that the category exists, is owned by the user and is an expense category, and refuses if one already exists for that month ("'Groceries' already has a budget for June 2026."). Finally it commits.
- **`update_budget(user_id, budget_id, amount)`** changes **only the amount**. Category and month are fixed once created.
- **`delete_budget(user_id, budget_id)`** deletes the budget and returns its `Month` so the route can redirect back to that month. Transactions are never touched.
- **`copy_previous_month(user_id, month)`** copies last month's `(category, amount)` pairs into `month` for any category without a budget yet. It is **additive and idempotent**: it never overwrites, and a second run creates nothing. It raises `ServiceError` when last month has no budgets at all. Rows are added in one session and committed once, so either all are copied or none are. It works across a year boundary (December → January) and returns the number created.

- **`save_budget_amounts(user_id, month, amounts)`** sets several budgets for one month at once, from a mapping of category id to amount, and returns a frozen `SaveResult(created, updated, skipped)` with a `saved` total. It exists for the AI budget review's approve step, and it re-checks every line because data can change while a review waits: the id must be an `int` naming one of the user's **expense** categories (checked in one query), and the amount must pass `validate_amount`. Failing lines are skipped and counted, never saved. Existing budgets for the month are updated and missing ones created; everything is committed once ("saving reviewed budgets"), so either all lines are saved or none, and nothing is committed when no line passes. Unlike `create_budget`, it overwrites an existing budget, because the user approved that exact amount.

Update and delete use `get_owned_or_404`, so another user's budget id returns 404.

## Routes

All routes sit under `/budgets` on a `protected_blueprint`. Month context comes from `?year=&month=`, parsed with `periods.parse_month`. An invalid month shows the current month with a warning flash.

| Route | Method | Behaviour |
|---|---|---|
| `/budgets/` | GET | Month picker, summary cards, budget list with progress, unbudgeted list, empty state |
| `/budgets/new` | GET/POST | Redirects with an info flash if every expense category already has a budget; `?category=<id>` preselects a category (used by the "Spending without a budget" links) |
| `/budgets/<id>/edit` | GET/POST | `BudgetAmountForm` (amount only) |
| `/budgets/<id>/delete` | POST | Through the confirmation modal; redirects to the budget's month |
| `/budgets/copy` | POST | Copy last month into the month in the query string; "nothing to copy" flashes as info or warning, not as an error |

When the optional AI features are on (`config.ASSISTANT_ENABLED`), the Budgets page header also shows **Review with AI**, linking to the budget review for the month on screen (`/budgets/review/?year=&month=`). The review suggests a budget per expense category and saves only the lines the user approves, through `save_budget_amounts`; see [AI Budget Review With Human Approval](../ai/budget-review.md).

`BudgetCreateForm.for_user` offers only the user's own expense categories that have no budget this month. Any other id fails "Not a valid choice" before the service runs, and the service checks ownership and type again.

## Presentation

Two macros in `_macros.html` render a line:

- **`budget_progress`** draws a Bootstrap progress bar with `role="progressbar"`. Its width is capped at `bar_width`, and `aria-valuetext` carries the real percentage plus "over budget by …" or "… left".
- **`budget_status`** shows the status as words plus a symbol: "▲ Over by …", "● Close to limit · … left" or "… left". The status never relies on colour alone.

The summary card labels an overall overspend as "Over budget by" with an absolute amount, never as a negative "Remaining".

On the **dashboard**, `main.dashboard` passes `budgets=summarize(...)` when the user has at least one active account. The template shows the budget card only when the user has recorded at least one transaction (`data.has_transactions`). The card lists at most four lines (most at risk first), counts how many are over, links to the full page, and nudges the user to create a budget when none exist. See [Dashboard and Analytics](../reporting/analytics-and-dashboard.md) and [Templates, UI and Client Scripts](../frontend/templates-and-ui.md).

## Tests

- `tests/test_budget_service.py`: exact storage on the 1st; invalid amounts; expense-only; foreign or missing categories; duplicates at the service and database level; the month range; what counts as spent (transfers excluded, archived history included, other users invisible); status boundaries; summary totals, ordering and unbudgeted spending; copy semantics; interactions with category retyping and deletion; and `save_budget_amounts` (creating and updating, re-checking every line against the user's expense categories, one commit, a failed commit changing nothing, no commit when nothing passes, and the month range).
- `tests/test_budget_pages.py`: the HTTP flows, empty states, accessible capped progress bars, form choices, CSRF, cross-user 404s, escaping of hostile category names, the configured currency, and the dashboard card.

## Known limits

From the README: budgets are per category and per calendar month only. There is no rollover of unspent amounts and no yearly budget.
