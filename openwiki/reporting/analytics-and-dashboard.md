---
type: reporting
title: Dashboard and Analytics
description: The read-only analytics layer behind the dashboard, analytics, budgets and reports pages. Covers the definitions of income, expenses and flows (transfers excluded, archived history included), the aggregation queries, savings rate and percent change, the Month and period helpers with safe URL parsing, how the dashboard and year analytics are assembled, and how results become chart JSON.
tags: [analytics, dashboard, aggregation, periods, charts, reporting]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-03T07:06:43.479Z
sources:
  - id: openwiki-source-450767d895c2c9c0e8fd21cc
    resource: repo://app/ai/report/facts.py
  - id: openwiki-source-6ff59aed575eade9edcd9b20
    resource: repo://app/main/routes.py
  - id: openwiki-source-827a84f5ebbd9af93bb12c19
    resource: repo://app/services/analytics_service.py
  - id: openwiki-source-7816ac9b49630fb4c23e3403
    resource: repo://app/services/chart_data.py
  - id: openwiki-source-83211387ba360c1beae56a71
    resource: repo://app/services/periods.py
  - id: openwiki-source-e6d76fa5ff021765e50a629e
    resource: repo://app/templates/analytics/index.html
  - id: openwiki-source-b7b895d609c2e5e00e8c931c
    resource: repo://tests/test_analytics_service.py
  - id: openwiki-source-e088f7a9d783a6c93a7b7e7d
    resource: repo://tests/test_dashboard.py
  - id: openwiki-source-3f95edd8e2b0597f9ab9a08e
    resource: repo://tests/test_periods.py
generated: { by: "claude-code", at: "2026-12-03T07:06:43.479Z" }
---

# Dashboard and Analytics

`app/services/analytics_service.py` is the read-only aggregation layer. It never writes. All of its maths uses `Decimal`, and every query filters by `user_id`. It feeds four places:

- the **dashboard** (`main.dashboard`, `/dashboard`)
- the **analytics** page (`/analytics/`)
- **budgets**, through `category_totals` (see [Monthly Category Budgets](../domain/budgets.md))
- **reports and CSV export**, through `period_totals`, `monthly_totals`, `category_totals` and `validate_scope` (see [Reports and CSV Export](reports-and-csv-export.md))

`app/services/periods.py` provides the calendar helpers, and `app/services/chart_data.py` turns results into chart payloads.

## Definitions

The module docstring fixes three definitions that every page shares:

- **Income and expenses** come from rows of `transactions` only. Transfers live in their own table, so they can never be counted as either, and there is no double counting (see [Transfers Between Accounts](../domain/transfers.md)).
- **Period flows include archived accounts' history.** A past month's figures never change because an account was archived later.
- **Balances** belong to `account_service`, and only active accounts count toward the total (see [Accounts and Derived Balances](../domain/accounts-and-balances.md)). Analytics never computes balances itself.

## Aggregation primitives

| Function | Returns | Query shape |
|---|---|---|
| `period_totals(user_id, start, end, scope)` | `PeriodTotals(income, expenses, count)` with `.net` and `.savings_rate` | `SUM(amount)`, `COUNT(id)` grouped by `type` over an inclusive date range |
| `monthly_totals(user_id, first, last, scope)` | One `MonthTotals` per month from `first` to `last`, **zero-filled** | `SUM` grouped by `EXTRACT(year)`, `EXTRACT(month)` and `type`. Months with no rows become zeros, and the series can cross year boundaries. |
| `category_totals(user_id, flow, start, end, scope)` | `CategorySpend(category_id, name, total, share)`, largest first | Joins categories and groups by `(id, name)`, which is valid under MySQL `ONLY_FULL_GROUP_BY`. `share` is a percentage of the total for the period. |
| `group_small_categories(items, keep=7)` | Keeps the 7 largest and folds the rest into one "Other (n categories)" item | Pure; used for the doughnut chart |
| `recent_transactions(user_id, limit=8, today)` | The latest transactions **up to and including today**; future-dated entries aren't "recent" | `joinedload` of account and category |
| `activity_bounds(user_id)` | `(earliest, latest)` transaction dates, or `None` | `MIN` / `MAX` |
| `year_choices(user_id, today)` | Years for pickers: from the first activity (or this year) to `max(next year, last activity)` | uses `activity_bounds` |

`Scope(account_id, category_id)` optionally narrows these queries. `validate_scope(user_id, scope)` raises `ServiceError` when an account or category id is not the user's. Reports call it before trusting ids that came from a URL.

### Rates and changes

- `savings_rate(income, net)` returns `net / income × 100`, quantised to 0.1. It returns **`None` when income is zero or less**, and pages show "—" with a hint. When spending exceeds income the rate is negative.
- `pct_change(current, previous)` returns the change in percent, quantised to 0.1. It returns **`None` when `previous` is zero**, and pages show "Nothing in <month> to compare" instead of a misleading +∞%.

## Periods and URL parsing

`Month` is a frozen dataclass holding `first` (always day 1). It has:

- properties: `year`, `number`, `last` (calendar-correct, including leap years), `param` (`YYYY-MM`), `label` ("June 2026") and `short_label` ("Jun 2026");
- `shift(n)`, which handles year boundaries arithmetically;
- `Month.of(day)`.

Helper functions are `current_month`, `months_between` (inclusive, empty if the range is reversed), `trailing_months`, `days_inclusive`, `year_start` and `max_year` (next year).

`parse_month(year, month)` reads the two **separate** query parameters `?year=2026&month=6`. They are separate so that a plain `<select>` form works without JavaScript. It returns `(Month, was_valid)`:

- both parameters missing → current month, valid;
- anything malformed or out of range (year below 2000 or above next year, month outside 1–12) → **current month with `was_valid=False`**. The route then flashes a warning instead of failing.

`parse_year` works the same way. Both accept only plain ASCII digits (`_is_ascii_number`). `str.isdigit()` alone would accept characters such as `²` or Arabic-Indic digits, and `int()` on those raises, which a crafted URL could turn into a 500.

## Dashboard

`main.dashboard`:

1. parses the month and flashes a warning if it was invalid;
2. calls `summarize_accounts` (active accounts and the **all-time** total balance, which is not limited to the month);
3. calls `build_dashboard(user_id, month)`;
4. calls `budget_service.summarize`, but only if the user has accounts;
5. gets `year_choices`;
6. builds `dashboard_charts(data)`.

`build_dashboard` returns a `Dashboard` with:

- `totals` for the month and `previous` for the month before;
- `income_change` and `expense_change`, computed with `pct_change`;
- `trend`: six months (`TREND_MONTHS`) of `MonthTotals` ending at the selected month;
- `spending`: expense category totals for the month;
- `recent`: the latest 8 transactions up to today;
- `has_transactions`: whether the user has any activity at all.

The template has three states:

- **onboarding**, when there are no accounts;
- **first-transaction prompt**, when there are accounts but no transactions;
- **full**: summary cards (balance, income, expenses, net, savings rate, change notes), the income-vs-expenses chart with a table fallback, spending by category, the budget card (see [Monthly Category Budgets](../domain/budgets.md)), the accounts list and recent transactions.

In the change notes, rising expenses are styled as bad and falling expenses as good, and the wording says so explicitly.

## Year analytics

`/analytics/?year=YYYY` calls `build_year_analytics(user_id, year)`. It fetches `monthly_totals` from **the previous December** through December of the selected year, so January can be compared with the month before it. It then walks the 12 months and builds a `MonthRow` for each:

- **`pending`**: a month after the current month that has no entries. Pending rows get no percentage change, and the chart shows them as **gaps rather than a drop to zero**. A past month with no activity is a real zero.
- `income_change` / `expense_change` compare each month with the one before.
- `cumulative_net` is the running total of net since January.

The `YearAnalytics` result also carries the year's `totals`, `spending` and `income_sources` (category totals in each direction) and `busiest_spending_month` (the month with the highest expenses, or `None`). A year with no transactions shows an empty state, and the page does not load Chart.js.

### The optional AI yearly report

When the AI features and the report's packages are present (`config.ASSISTANT_ENABLED and config.REPORT_ENABLED`), the Analytics header shows **Yearly report with AI** next to the year picker. It links to `/analytics/report/?year=<year on screen>`. The report builds on the same services:

- **Facts table.** Built by plain code (`app/ai/report/facts.py`) from `build_year_analytics`, `period_totals` for the previous year, `budget_service.summarize`, `transfer_service.transfer_totals` and `account_service.summarize_accounts`.
- **Analysts' tools.** They call the same read functions.

So a report's figures always match what this page shows for that year. The year the report accepts is checked against `year_choices`, like the picker. See [AI Yearly Report: Deep Agent, Tools and Limits](../ai/yearly-report-agent.md) and [Background Jobs, Pages and Safe Output](../ai/yearly-report-jobs-and-pages.md).

## Chart payloads

`chart_data.dashboard_charts(data)` and `analytics_charts(analytics)` return plain dicts that the template embeds with `|tojson`:

```json
{
  "currency": {"code": "USD", "locale": "en-US"},
  "incomeExpense": {"labels": [...], "income": ["1200.00", ...], "expenses": [...], "net": [...], "cumulative": [...]},
  "category": {"labels": [...], "values": [...], "shares": [...]}
}
```

- Amounts are **2-dp strings** produced with `format(value, "f")`. All arithmetic has already been done in `Decimal` on the server.
- `category` is passed through `group_small_categories`.
- For analytics, `net` and `cumulative` are `null` for pending months. `cumulative` only exists in the analytics payload.

Rendering is covered in [Templates, UI and Client Scripts](../frontend/templates-and-ui.md), and number serialisation in [Money, Validation and Currency Display](../concepts/money-and-validation.md).

## Tests

- `tests/test_analytics_service.py`:
  - zeros for empty users;
  - exact decimal totals, negative net, and no savings rate without income;
  - inclusive month boundaries;
  - transfers never counted, and archived history kept in flows;
  - scoping, including rejection of another user's ids;
  - zero-filled series across years;
  - category shares and folding;
  - `pct_change` and savings-rate helpers;
  - dashboard comparison;
  - recent transactions (limit, future dates excluded);
  - year rows with running net and pending months;
  - year choices.
- `tests/test_dashboard.py`:
  - onboarding states and quiet months;
  - summary cards, with the total balance not limited to the month;
  - good/bad change styling;
  - invalid months that never cause an error;
  - transfers and archived accounts;
  - an exact decimal-string payload;
  - the SRI-pinned Chart.js;
  - chart JSON that can't break out of its `<script>`;
  - text alternatives;
  - cross-user isolation.
- `tests/test_analytics_page.py`: summary cards, the 12-row table, the running net and payload, future months as gaps versus past zeros, ranked categories, empty states, bad years, picker links and isolation.
- `tests/test_periods.py`: `Month` properties, leap years, year-crossing shifts, ranges, and `parse_month` defaults, invalid input and the next-year limit.
