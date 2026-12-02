---
type: concept
title: Money, Validation and Currency Display
description: How Ledgerly keeps money exact from form input to database to output. Covers Decimal-only validation rules and limits, the shared validators used by both WTForms and services, how amounts are serialised for charts and CSV, and the presentation-only CURRENCY_CODE and CURRENCY_LOCALE formatting.
tags: [money, decimal, validation, currency, babel, forms]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-8c81b1b875c9c2d42285e6f0
    resource: repo://app/__init__.py
  - id: openwiki-source-4d406555ba64f2d5be87229b
    resource: repo://app/currency.py
  - id: openwiki-source-bff11afbb0300837db6cfc9f
    resource: repo://app/forms_common.py
  - id: openwiki-source-7816ac9b49630fb4c23e3403
    resource: repo://app/services/chart_data.py
  - id: openwiki-source-c7cef0558cb1d73f70d28d81
    resource: repo://app/services/validation.py
  - id: openwiki-source-325ef1d40989c60d7f878d39
    resource: repo://app/static/js/charts.js
  - id: openwiki-source-5520ee59d6bb181c6301cffd
    resource: repo://app/templates/accounts/form.html
  - id: openwiki-source-35073d775085e96d8151228d
    resource: repo://app/templates/transactions/form.html
  - id: openwiki-source-a8912e82892366660332de7b
    resource: repo://tests/test_currency.py
  - id: openwiki-source-da94acb34ff6de8a4fc2d0c8
    resource: repo://tests/test_validation.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Money, Validation and Currency Display

Ledgerly treats money as **exact decimal values everywhere**. Amounts are stored as `DECIMAL(14, 2)` (see [Data Model and Schema](../architecture/data-model.md)), computed with Python `Decimal`, and never converted to `float` on the server. Currency is a **display setting only**: changing it re-labels the same stored numbers and needs no migration.

## One set of rules, used in two places

`app/services/validation.py` holds the rules for money, dates and free text. Its docstring states the contract: *the service layer is the authority, and form validators simply call these functions so the rules live in one place.*

- **Services** call `validate_amount`, `validate_date` and `clean_text` directly on every write. This covers accounts, transactions, transfers, budgets and report filters. Any failure raises `ServiceError`, with a message that is safe to show the user.
- **Forms** wrap the same functions through `amount_validator()` and `date_validator()` in `app/forms_common.py`. Each wrapper calls the service function and turns a `ServiceError` into a WTForms `ValidationError`, so the error appears inline next to the field. A wrapper skips `field.data is None`, because WTForms has already reported unparseable input.

A rule therefore only has to change once, in `validation.py`, and it applies to both the inline form error and the service-level check. The service-level check still runs when a service is called without a form (from tests, or from another service).

## `validate_amount`

`validate_amount(value, *, field="Amount", allow_negative=False) -> Decimal`

| Check | Behaviour |
|---|---|
| Python `float` input | Rejected outright ("must be a valid number"). `Decimal(0.1)` would carry binary noise, so floats are never accepted for money. |
| Parse | Accepts a `Decimal` as is; otherwise `Decimal(str(value).strip())`. Anything unparseable (including `None` and `""`) is rejected. |
| Non-finite | `NaN` and `±Infinity` parse as `Decimal` but break comparisons, so they are rejected first. |
| Precision | More than two decimal places (exponent `< -2`) is rejected, so `1.005` is an error, not a silent rounding. |
| Sign | By default the amount must be `> 0`. `allow_negative=True` allows zero and negatives, which is used only for an account's **opening balance** (for example a credit card that starts in debt). |
| Range | `abs(amount)` must be `<= MAX_AMOUNT = 999999999999.99`, the largest value `DECIMAL(14, 2)` can hold. |
| Output | `amount.quantize(CENT)`, so `"12.5"` becomes `Decimal("12.50")` and `"1000"` becomes `Decimal("1000.00")`. |

The database `CHECK (amount > 0)` constraints on transactions, transfers and budgets back up the positive-amount rule.

## `validate_date`

`validate_date(value, *, field="Date") -> date` requires a real `datetime.date`; strings and `None` are rejected. The date must fall between **`MIN_DATE = 2000-01-01`** and **today + `MAX_FUTURE_DAYS` (366 days)**, and the error message states the allowed range. Other modules reuse these bounds:

- `periods.parse_month` and `parse_year` reject years before `MIN_DATE.year` and after next year (`max_year()`).
- `budget_service._check_month` uses the same year bounds.
- `report_service` validates both ends of a report range with `validate_date`.

See [Dashboard and Analytics](../reporting/analytics-and-dashboard.md) and [Reports and CSV Export](../reporting/reports-and-csv-export.md).

## `clean_text`

`clean_text(value, *, field, max_len, required=False) -> str` strips whitespace and treats `None` as `""`. It enforces `required` and `max_len`, and rejects any **control character** (code point `< 32`, which includes newlines and tabs). Account names (100), category names (80), and transaction and transfer descriptions (255) all go through it. The WTForms fields also carry a `strip_text` filter and a `Length` validator, so the length error appears inline as well.

## Exact arithmetic downstream

Once validated, amounts stay `Decimal`:

- Aggregates from SQL (`func.sum`) are wrapped in `Decimal(...)` and quantised to `CENT` (`account_service.account_balances`, `analytics_service.period_totals` and others).
- Percentages use `Decimal` too. Savings rate and percentage change are quantised to 0.1 (`PERCENT`). Budget usage percentages round **down** (`ROUND_DOWN`), so 99.96% never shows as 100.0% while still under the limit. Budget status compares the exact numbers (`spent * 100 >= limit * 80`), not a rounded percentage. See [Monthly Category Budgets](../domain/budgets.md).
- Sums use `sum(..., ZERO)` with a `Decimal("0.00")` start value, so an empty list still produces a `Decimal`.

## How amounts leave the server

| Destination | Format | Where |
|---|---|---|
| HTML | Locale-formatted currency string through the `currency` Jinja filter | `app/currency.py::format_money` |
| Chart JSON | Plain fixed-point **strings** (`format(value, "f")`), for example `"1234.50"`. The browser converts them to numbers only to draw, and `null` is kept for gaps. | `app/services/chart_data.py`, `app/static/js/charts.js` |
| CSV export | Plain fixed-point text with no symbol or thousands separator (`plain_amount`), plus a separate signed-amount column | `app/services/report_service.py` |

Sending decimal strings rather than JSON numbers means no float rounding happens before the browser. The server did all real arithmetic beforehand. See [Templates, UI and Client Scripts](../frontend/templates-and-ui.md) for the client side.

## Currency display (`CURRENCY_CODE`, `CURRENCY_LOCALE`)

`app/currency.py` formats amounts with Babel based on two config values, both read from the environment by `BaseConfig`:

- `CURRENCY_CODE`: an ISO 4217 code (default `USD`)
- `CURRENCY_LOCALE`: a number-format locale (default `en_US`)

**Start-up validation.** `create_app` calls `validate_currency_settings(code, locale)`. The code is stripped, upper-cased and checked against `babel.numbers.list_currencies()`; the locale must parse with `babel.Locale.parse`. A bad value raises `ConfigError` with an example of valid input, so the app refuses to start rather than mis-formatting money. A lowercase code such as `gbp` is accepted and normalised.

**Formatting.** `format_money(value)` calls `format_currency(Decimal(value), code, locale=locale, currency_digits=False, format_type="standard")`. Setting `currency_digits=False` means the stored two decimals are always shown, even for currencies whose standard precision is zero. For example, JPY `10.55` displays as `¥10.55`, because hiding the stored cents would misrepresent the data.

**Templates and inputs.** `currency_symbol()` provides the symbol shown in money input prefixes, and `currency_code()` exposes the code. Chart payloads carry `{"code", "locale"}` (with `_` turned into `-` for `Intl.NumberFormat`).

**No hard-coded symbols.** `tests/test_currency.py` scans every `.html` and `.py` file under `app/` except `currency.py`, and fails if a literal `£ € ¥ ₹` or `$<digit>` pattern appears. Any new user-facing money text must go through `currency` / `currency_symbol`. Tests always pin `USD` / `en_US` in `TestingConfig`, so a developer's `.env` cannot change test expectations.

## Tests

- `tests/test_validation.py`: normalisation to two places; rejection of zero, negatives, `NaN`, `Infinity`, `1.005`, `1e20`, out-of-range values, floats and `None`; `allow_negative`; date bounds; `clean_text` rules.
- `tests/test_currency.py`: USD defaults, configurable code and locale (GBP/en_GB, EUR/de_DE, JPY), invalid code or locale rejection, start-up refusal, the hard-coded-symbol guard, and page-level checks that every money page uses the configured currency.
