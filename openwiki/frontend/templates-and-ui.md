---
type: frontend
title: Templates, UI and Client Scripts
description: How Ledgerly renders its server-side UI. Covers the Jinja layout hierarchy, shared macros for accessible form fields, amounts, the confirmation modal, period pickers, budget progress and pagination, the progressive-enhancement JavaScript, chart data embedding and Chart.js rendering, CDN assets pinned with SRI, and the CSS design tokens.
tags: [frontend, jinja, templates, javascript, chartjs, accessibility, bootstrap]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-03T07:06:43.479Z
sources:
  - id: openwiki-source-00f8de76ffbaa0c0ab30d52b
    resource: repo://app/static/css/app.css
  - id: openwiki-source-c10cd8c4e84c950245753788
    resource: repo://app/static/js/app.js
  - id: openwiki-source-7410d6793237d63612b55057
    resource: repo://app/static/js/assistant.js
  - id: openwiki-source-325ef1d40989c60d7f878d39
    resource: repo://app/static/js/charts.js
  - id: openwiki-source-1f1059a0fbcb49c40122a5e8
    resource: repo://app/templates/_macros.html
  - id: openwiki-source-e6d76fa5ff021765e50a629e
    resource: repo://app/templates/analytics/index.html
  - id: openwiki-source-9ab282809a4eefc7e7cabd10
    resource: repo://app/templates/app_base.html
  - id: openwiki-source-71977f47e647491d984bb3f3
    resource: repo://app/templates/auth/_layout.html
  - id: openwiki-source-e03dbcb13cc2de8486b3856f
    resource: repo://app/templates/base.html
  - id: openwiki-source-ba2988b553bf9d0a6645d55f
    resource: repo://app/templates/main/dashboard.html
  - id: openwiki-source-a8912e82892366660332de7b
    resource: repo://tests/test_currency.py
generated: { by: "claude-code", at: "2026-12-03T07:06:43.479Z" }
---

# Templates, UI and Client Scripts

All HTML is rendered on the server with Jinja (autoescaping on) and styled with Bootstrap 5.3 plus `app/static/css/app.css`. JavaScript is **progressive enhancement only**: every form, filter, picker and destructive action works without scripts, and the scripts add convenience. The only feature that needs JavaScript and network access is the charts. Each chart also has a table or list with the same figures. The optional AI pages follow the same rule: the yearly report's waiting page polls with JavaScript but reloads itself without it.

## Layout hierarchy

```
base.html                  <html lang="en">, fonts, Bootstrap CSS/JS (SRI-pinned), {% block head_extra %},
│                          {% block body %}, {% block scripts %}
├── auth/_layout.html      sign-in / sign-up shell: decorative brand panel (aria-hidden) + card; loads js/auth.js
│   ├── auth/login.html
│   └── auth/register.html
└── app_base.html          signed-in shell: skip link, sidebar nav, top bar with POST logout, flashes,
    │                      shared confirmation modal; loads js/app.js then {% block page_scripts %}
    ├── main/dashboard.html, analytics/index.html, reports/index.html
    ├── accounts/, transactions/, transfers/, categories/, budgets/ (index.html + form.html)
    ├── assistant/index.html, budget_review/index.html,           optional AI pages (see the
    │   yearly_report/index.html + job.html                       AI section of this wiki)
    └── errors/404.html
```

`app_base.html` defines the navigation as a list of `(endpoint, label, blueprint)` tuples. An **Assistant** entry is appended only when `config.ASSISTANT_ENABLED` is true. The active item is the one whose blueprint matches `current_section`, and it gets `aria-current="page"`. `current_section` is `request.blueprint` unless the view passes `active_nav`: the budget review passes `"budgets"` and the yearly report passes `"analytics"`, so those pages keep their parent section highlighted.

`base.html` has a `{% block head_extra %}` inside `<head>`. The yearly report's waiting page uses it for `<noscript><meta http-equiv="refresh" content="10"></noscript>`, so the page refreshes itself when JavaScript is off. On narrow screens the sidebar becomes a Bootstrap `offcanvas-lg` panel with a "Menu" button. The logout control is a POST form with a CSRF token, not a link (see [Authentication and Sessions](../security/authentication.md)).

## Shared macros (`_macros.html`)

| Macro | Purpose |
|---|---|
| `field(f, …)` | Renders a WTForms field with Bootstrap validation styling. It links error and hint text to the input through `aria-describedby`, sets `aria-invalid` on errors, and adds a show/hide toggle to password fields. `prefix=` adds an input-group label, used for `currency_symbol()` on money inputs. |
| `flashes()` | Renders flashed messages as dismissible alerts using the flash category (`success`, `danger`, `warning`, `info`) |
| `amount(value, flow)` | Signed, coloured money: `+` for income, `−` for expense, through the `currency` filter |
| `balance(value)` | Shows a balance in red when negative |
| `confirm_button(action, title, body, label, next_url)` | A button that opens the shared confirmation modal, with the POST target and text passed as `data-confirm-*` attributes |
| `stat_card`, `change_note` | Headline numbers, and percentage change shown with an arrow **and** words, so colour is never the only cue |
| `month_picker`, `year_picker` | GET forms with previous/next links, `<select>`s marked `data-autosubmit`, a visible "Go" button, and a "This month/year" reset |
| `share_bar(share)` | A small horizontal share bar, capped at 100% and `aria-hidden` |
| `budget_progress(l)`, `budget_status(l)` | Budget progress bar with `role="progressbar"` and an honest `aria-valuetext`, plus a status tag in words and a symbol (see [Monthly Category Budgets](../domain/budgets.md)) |
| `render_pagination(p)` | Bootstrap pagination for a Flask-SQLAlchemy `Pagination`. Links use the `page_url()` global so active filters are kept. It renders nothing when there is only one page. |

The `currency` filter and the `currency_symbol` / `page_url` / `month_names` globals are registered in `create_app` (see [Application Architecture](../architecture/overview.md)).

## Scripts

| File | Loaded by | Behaviour |
|---|---|---|
| `js/app.js` | `app_base.html` | Submits a picker form as soon as a `select[data-autosubmit]` changes. Fills the shared `#confirmModal` from the triggering button: it sets the form `action`, title, body and the hidden `next` value. |
| `js/auth.js` | `auth/_layout.html` | Show/hide password toggle that updates the button text and `aria-label` |
| `js/transaction_form.js` | transaction form | Hides and disables category options whose `data-type` doesn't match the selected type. The server re-validates the type (see [Transactions and Categories](../domain/transactions-and-categories.md)). |
| `js/charts.js` | dashboard, analytics | Builds Chart.js charts from embedded JSON (below) |
| `js/assistant.js` | assistant, budget review, yearly report pages | A form with `data-busy-label` swaps its button text, fills its `[data-busy-status]` live region, and disables the button on the next tick so it can't be sent twice; the state is reset on `pageshow` (Back button). On load it focuses the first `.is-invalid` field, else the first `[data-focus-on-load]` element (a new answer, review heading or finished report). |
| `js/report_status.js` | yearly report waiting page only | Polls the job's `data-status-url` (every 3 s, backing off to 15 s) and reloads the page once the job is done or failed. It updates the `role="status"` text while running and stops with a "Check again" hint after 5 failed checks or 10 minutes. See [AI Yearly Report: Background Jobs, Pages and Safe Output](../ai/yearly-report-jobs-and-pages.md). |

### The confirmation modal

`app_base.html` contains **one** modal holding a POST form with `csrf_token` and a hidden `next` input. Every destructive action calls `confirm_button(...)` instead of placing its own form in the page: deleting a transaction, transfer, category or budget, and archiving an account. When the modal opens, `app.js` copies the button's `data-confirm-action`, `-title`, `-body` and `-next` values into it. Jinja autoescapes the attribute values, and the script writes them with `textContent`, never `innerHTML`, so record names can't inject markup. The transaction list passes `next_url=request.full_path`, so a delete returns to the same filtered page. The server checks `next` with `is_safe_redirect` before using it.

## Charts

**Data embedding.** A route builds a payload with `chart_data.dashboard_charts` or `analytics_charts` (see [Dashboard and Analytics](../reporting/analytics-and-dashboard.md)). The template writes it into the page as:

```html
<script type="application/json" id="chart-data">{{ charts|tojson }}</script>
```

Jinja's `tojson` escapes `<`, `>`, `&` and `'`, so a category name can't close the script tag. Amounts arrive as decimal **strings**, and `null` marks gaps.

**Rendering.** `charts.js` parses `#chart-data` and exits quietly if the element or `Chart` is missing. It then finds every `canvas[data-chart]` and calls the builder named by `data-chart`, reading from `data[data-source || data-chart]`:

- `incomeExpense`: grouped bars of income and expenses per month;
- `netFlow`: a line of net per month plus a dashed running total, using the `incomeExpense` source. `null` values stay `null`, so months that haven't happened yet show as gaps instead of dropping to zero;
- `category`: a doughnut of spending share. The palette's last grey slot is reserved for the "Other (n categories)" slice.

Money axes and tooltips use `Intl.NumberFormat` with the payload's currency code and locale. Colours and fonts are read from CSS custom properties (`--gain`, `--loss`, `--brand`, `--ink`, `--font-body`), so charts match the theme. Animation is turned off when `prefers-reduced-motion: reduce` is set.

**Accessibility.** Each `<canvas>` has `role="img"` and an `aria-label` that points to the same figures in text. The dashboard's income-vs-expenses chart has a "View as a table" `<details>`. The category chart has a ranked list, and analytics has a month-by-month table.

**Loading.** Chart.js 4.4.3 is loaded from jsDelivr with an SRI `integrity` hash, and only on pages that have chart data. The dashboard loads it only when the user has accounts and at least one transaction. Analytics loads it only when the selected year has transactions. Without network access the charts don't render, but the tables and totals still work (a known limitation listed in the README).

## Third-party assets

`base.html` loads Bootstrap 5.3.3 CSS and its JS bundle from jsDelivr, each with an `integrity` hash and `crossorigin="anonymous"`, plus the DM Sans and DM Serif Display fonts from Google Fonts. No other remote scripts are used.

## Styling and accessibility conventions

`app.css` starts with design tokens: warm paper backgrounds (`--paper`), deep ledger green (`--brand`), `--gain` and `--loss`, and the body and display fonts. It overrides Bootstrap variables so link colours and secondary text pass WCAG AA contrast on the paper background. Other conventions:

- A skip link to `#main`, a visible `:focus-visible` outline, and landmarks (`nav`, `main`, `header`). Each page has a single `<h1>`, and table headers are scoped.
- Status is shown with words and symbols, not colour alone (change notes, budget tags, archived badges).
- Money is always formatted through `currency` and `currency_symbol`. A test fails if a currency symbol is hard-coded in any template (see [Money, Validation and Currency Display](../concepts/money-and-validation.md)).
- Filter panels collapse on phones and stay open when a filter is active or invalid.
- AI output is never trusted as HTML. The assistant's answer and the review's reasons are autoescaped plain text. The yearly report's Markdown is rendered with raw HTML, links and images disabled, inside `.report-body`.

The AI pages add their own CSS blocks at the end of `app.css`:

- **Assistant and review:** `.assistant-*` and `.review-*` (form surfaces, per-line fieldsets).
- **Yearly report:**
  - `.report-stack` and `.report-panel` lay out the page;
  - `.report-progress` has a pulsing dot whose animation stops under `prefers-reduced-motion`;
  - `.facts-table` is the key-figures table, styled like a ledger with tabular numbers and right-aligned values;
  - `.report-body` is a readable text column of about 68 characters for the rendered Markdown, with display-font `h2`s and brand-coloured list markers.

`tests/test_currency.py` holds regression guards for these conventions in two sections:

- **"Issues found during the real-browser review"**: no hard-coded currency in the brand panel; the `.sidebar.offcanvas-lg` background override (Bootstrap otherwise makes the desktop sidebar transparent and its text unreadable); the filter-panel collapse behaviour; and the pagination footer appearing only when there are multiple pages.
- **"Accessibility details"**: error and hint text linked to inputs; the skip link, landmarks and scoped headers; a single `h1`; and the labelled confirmation modal.
