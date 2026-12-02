---
type: reporting
title: Reports and CSV Export
description: How the Ledgerly reports page and its two CSV exports work. Covers the year-to-date default filters, date-range and ownership validation with a safe fallback, report assembly from the analytics primitives, CSV streaming with a UTF-8 BOM and batched reads, spreadsheet formula-injection protection, filenames built only from validated dates, and the hardened redirect on export errors.
tags: [reports, csv, export, formula-injection, filters, reporting]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-da71ffe09a477078663af370
    resource: repo://app/reports/forms.py
  - id: openwiki-source-01b46208366344a811e575cf
    resource: repo://app/reports/routes.py
  - id: openwiki-source-28039233c3539611ef4226a2
    resource: repo://app/services/report_service.py
  - id: openwiki-source-6f310f52423de925a6bd3e4f
    resource: repo://tests/test_reports.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Reports and CSV Export

The **Reports** page (`/reports/`) shows income, expenses and net for any date range, optionally narrowed to one account and/or one category. It includes a month-by-month table and per-category breakdowns. Two CSV exports use the same filters:

- `/reports/export/transactions.csv`: every matching transaction
- `/reports/export/summary.csv`: the monthly summary plus a total row

The logic lives in `app/services/report_service.py`, which is read-only and filters every query by `user_id`. Routes are in `app/reports/routes.py` and the filter form in `app/reports/forms.py`.

## Filters

`ReportFilters(date_from, date_to, account_id=None, category_id=None)` is a frozen dataclass. Its `.scope` property returns the analytics `Scope(account_id, category_id)`.

**Defaults.** `default_filters(today)` is **year to date**: from 1 January to today.

**Form.** `ReportFilterForm` reads from the GET query string. It has no CSRF because it changes nothing:

- `date_from` and `date_to` are optional `DateField`s with `date_validator`.
- `account` and `category` are `SelectField`s whose choices are "All" plus the user's own records. **Archived accounts stay selectable** and are labelled "(archived)", because their history is part of reports.
- A reversed range gives an inline error on `date_to`.
- `to_filters()` replaces any blank or invalid field with its default. A bad date therefore falls back to the year-to-date boundary rather than discarding the whole request.

**Service validation.** `validate_filters(user_id, filters)` runs again on the service side, whether or not a form was involved:

- both dates must pass `validate_date` (2000-01-01 up to one year ahead);
- `date_to >= date_from`;
- the range must be **at most 3660 days (about 10 years)**. `MAX_RANGE_DAYS` bounds both the monthly table and the export size;
- `validate_scope` rejects an account or category id that is not the user's.

**Route fallback.** `_filters_from_request()` builds the form, validates it, converts it to filters and calls `validate_filters`. If the service raises, the page uses `default_filters()` and flashes "<reason> Showing year to date instead." Bad input of any kind (malformed dates, reversed ranges, more than 10 years, another user's ids) produces a warning, never a 500 and never another user's data.

**Showing the applied range.** `form.show_effective(filters)` fills any date box the user left blank with the date actually used. Without it, the page would report on "year to date" while both inputs looked empty. Boxes the user typed into, even with invalid values, are left as typed.

**Links.** `_query(filters)` builds the canonical query string for export links from **validated** values only (`date_from`, `date_to`, plus `account`/`category` when set).

## Building a report

`build_report(user_id, filters)` validates the filters, then combines the analytics primitives (see [Dashboard and Analytics](analytics-and-dashboard.md)):

- `totals`: `period_totals` over the range and scope;
- `months`: `monthly_totals` from `Month.of(date_from)` to `Month.of(date_to)`, with a zero-filled row for every month even when it's empty;
- `expense_categories` and `income_categories`: `category_totals` in each direction.

Because reports reuse the analytics definitions, **transfers are excluded** and **archived accounts' history is included**.

## CSV export

### Response

`_csv_response(kind, rows_factory)` re-parses the filters. If the service raised **or** the form has errors, it does **not** export. It flashes a warning and redirects to `/reports/` with only the four known filter keys (`date_from`, `date_to`, `account`, `category`) copied from the request. Raw `request.args` are never passed into `url_for`, because names such as `_external`, `_anchor` and `_scheme` have special meaning there and could otherwise redirect off-site. A test sends exactly those parameters and checks that the redirect stays relative.

When the filters are valid, the response is:

- `Response(stream_with_context(csv_stream(rows)), mimetype="text/csv")` with `Content-Type: text/csv; charset=utf-8`;
- `Content-Disposition: attachment; filename="<kind>_<from>_to_<to>.csv"`. `export_filename` builds the name **only from validated ISO dates** and a fixed `kind`, so user text can never reach the header.

### Streaming

`csv_stream(rows)` first yields a UTF-8 **BOM** (`﻿`) so Excel detects the encoding. It then writes each row with `csv.writer` (`\r\n` line endings) into a reused `StringIO` and yields the text one row at a time. `transaction_rows` runs its query with `execution_options(yield_per=500)` (`EXPORT_BATCH`), so large exports are fetched in batches instead of being loaded all at once. Quotes, commas and Unicode in descriptions round-trip correctly.

### Transactions file

Header: `Date, Type, Account, Category, Description, Amount, Signed amount`. Rows are ordered by date and then id, with account and category eager-loaded. `Amount` is the stored positive value. `Signed amount` is positive for income and negative for expense. Both use `plain_amount()`: fixed-point, two decimals, with no currency symbol or thousands separator, so spreadsheets parse them as numbers. An export with no matches contains just the header.

### Summary file

Header: `Month, Income, Expenses, Net, Savings rate (%)`. There is one row per month (`YYYY-MM`) and then a `Total` row. The savings rate is blank when the month had no income.

### Formula-injection protection

`safe_cell(value)` prefixes a `'` to any text that starts with `=`, `+`, `-`, `@`, a tab or a carriage return (`FORMULA_PREFIXES`). It is applied to **account names, category names and descriptions**. Without it, a description such as `=HYPERLINK(...)` would run as a formula when the file is opened in Excel or Sheets. Numeric columns and dates are generated by the server and are not user text. Values that merely contain `=` (`a=b`) or start with a space are left unchanged.

## Tests

`tests/test_reports.py` covers:

- the page: totals, inclusive date ranges, account, category and combined filters, the zero-filled monthly table, category breakdowns, the year-to-date default, date boxes showing the applied range, escaping of hostile echoed values, the empty state, exclusion of transfers, and archived accounts staying in reports;
- error handling: bad filters never causing an error, an inline error for reversed dates, refusal of ranges over 10 years, and foreign ids rejected through both HTTP and the service;
- export content: headers and content, the same filters as the page, formula-injection neutralisation (including in names), CSV round-tripping, plain decimals, and a header-only empty export;
- export safety: per-user isolation, redirects (instead of leaks) on bad or foreign filters, and the `url_for` special-argument hijack attempt;
- unit tests for `safe_cell`, `plain_amount` and the BOM.

See also [Access Control, Data Isolation and Hardening](../security/access-control-and-hardening.md).
