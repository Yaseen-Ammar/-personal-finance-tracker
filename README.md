# Ledgerly: Personal Finance Tracker

A full-stack personal finance web application built with **Flask** and **MySQL 8**.
Track income and expenses across multiple accounts, move money between them,
and understand your finances through a dashboard, analytics and exportable reports.

![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![Flask](https://img.shields.io/badge/flask-3.x-lightgrey)
![MySQL](https://img.shields.io/badge/mysql-8.0-orange)
![Tests](https://img.shields.io/badge/tests-450%2B%20passing-brightgreen)
![Coverage](https://img.shields.io/badge/coverage-98%25-brightgreen)
![License](https://img.shields.io/badge/license-Apache--2.0-blue)

> **Status:** Phases 1-5 are complete (authentication, accounts, transactions,
> transfers, categories, dashboard, analytics, reports, budgets), along with the
> optional AI features (assistant, budget review, yearly report). Hardening is the
> next phase. See the [roadmap](#roadmap).

## Screenshots

> Captured from a real browser session using generated demo data.

**Dashboard**: balances, monthly income and expenses, change versus last month, a 6-month trend and spending by category.

![Dashboard](docs/screenshots/dashboard.jpg)

**Analytics**: a full year of income and expenses, spending by category, and a month-by-month comparison.

![Analytics](docs/screenshots/analytics.jpg)

**Transactions**: search, filter, sort and paginate, with edit and delete (with confirmation) on every row.

![Transactions](docs/screenshots/transactions.jpg)

**Reports**: any date range, account and category, with a monthly summary and CSV export.

![Reports](docs/screenshots/reports.jpg)

**Sign in**

![Sign in](docs/screenshots/sign-in.jpg)

## Features

**Accounts and money movement**
- Multiple accounts (cash, checking, savings, credit card, investment, other)
- Balances are **calculated** from the opening balance plus transactions and transfers, never stored, so they cannot drift out of sync
- Transfers between your own accounts that are never counted as income or expenses
- Archive an account once its balance is zero; archived accounts are read-only and can be restored

**Transactions and categories**
- Add, edit and delete income and expense transactions, with a confirmation dialog on delete
- Search by description, filter by type, category, account and date, sort by date or amount, and paginate
- Default categories for every new user, plus custom categories with sensible rules (a category in use cannot be deleted or re-typed)

**Budgets**
- Monthly spending limits per expense category, with a progress bar showing how much is used and how much is left
- Clear status that never relies on colour alone: fine, **close to limit** (80% or more), or **over budget**, with the exact overspend
- A budgets summary on the dashboard, a list of spending that has no budget yet, and one-click "copy last month's budgets"
- Calculated from the same figures as the dashboard: transfers are never spending, and the maths is exact `Decimal`

**Dashboard, analytics and reports**
- Monthly dashboard: total balance, income, expenses, net cash flow, savings rate, change versus the previous month, and recent transactions
- Interactive [Chart.js](https://www.chartjs.org/) charts: income vs expenses, spending by category, cash-flow trend with running total
- Year analytics with a month-by-month comparison table
- Reports filtered by date range, account and category, with **CSV export** of transactions and a monthly summary
- A configurable display currency (`CURRENCY_CODE` / `CURRENCY_LOCALE`)

**AI assistant (optional)**
- Ask questions about your own finances in plain English, such as "How much did I spend on groceries last month?" or "Am I over budget anywhere this month?"
- Built with LangChain (`create_agent`) and Google Gemini; switched off and hidden unless configured (see [AI assistant](#ai-assistant-optional))
- Monthly budget review: the AI suggests a budget for each expense category with a short reason, and you accept, change or reject each one before anything is saved (a LangGraph graph with a human approval step; see [AI budget review](#ai-budget-review-optional))
- Yearly financial report: a Deep Agents agent plans the report, asks three analysts about your trends, budgets and accounts, and writes a summary, findings and suggestions beside a table of key figures worked out by the app (see [AI yearly report](#ai-yearly-report-optional))

**Interface**
- Responsive Bootstrap 5 layout with sidebar navigation (slide-out menu on small screens)
- Keyboard accessible, with a skip link, labelled form errors, text alternatives for every chart, and colours checked against WCAG AA contrast

## Security and data integrity

| Concern | How it is handled |
|---|---|
| Passwords | Hashed with scrypt (salted per password); uniform "invalid email or password" errors; timing equalised for unknown emails |
| Sessions and forms | CSRF protection on every state-changing form; HttpOnly, SameSite cookies; open-redirect protection on `?next=` |
| Secrets | Read from a local `.env` that is git-ignored; `.env.example` holds placeholders only; database passwords are URL-escaped and masked in logs |
| Data isolation | Every query is scoped to the signed-in user; other users' records return 404. At the database level, **composite foreign keys** `(user_id, id)` make MySQL itself reject a transaction that points at another user's account or category |
| Money | Stored as `DECIMAL(14,2)` and calculated with Python `Decimal`; `NaN`, infinity, more than two decimal places and out-of-range values are rejected; no floats |
| SQL | SQLAlchemy ORM only, with whitelisted sort keys and escaped `LIKE` wildcards |
| CSV export | Spreadsheet formula injection is neutralised (cells starting with `=`, `+`, `-` or `@` are prefixed) |
| Errors | Database errors are logged by class only, never with SQL or user data |
| Frontend | Bootstrap and Chart.js are pinned with Subresource Integrity hashes; JSON for charts is embedded safely |

## Tech stack

Python 3.12 · Flask · Flask-SQLAlchemy · Flask-Migrate (Alembic) · Flask-Login · Flask-WTF ·
MySQL 8 (PyMySQL) · Jinja2 · Bootstrap 5 · Chart.js · Babel · pytest

## Getting started

### Prerequisites
- Python 3.12 or newer
- MySQL Server 8.0 (MySQL Workbench is handy for managing it)
- Git

### 1. Clone and create a virtual environment

```powershell
git clone https://github.com/Yaseen-Ammar/-personal-finance-tracker.git
cd ./-personal-finance-tracker
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

> The repository name starts with a hyphen, so use the `./` prefix shown above or the shell may read it as an option.

### 2. Create the database

In MySQL Workbench (or the `mysql` client) run:

```sql
CREATE DATABASE IF NOT EXISTS personal_finance_tracker
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
```

### 3. Configure your environment

```powershell
Copy-Item .env.example .env           # macOS/Linux: cp .env.example .env
```

Open `.env` in your editor and fill in your values. **Never commit this file** (it is already in `.gitignore`).

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Signs session cookies. Generate one with `python -c "import secrets; print(secrets.token_hex(32))"` |
| `MYSQL_USER`, `MYSQL_PASSWORD` | Your MySQL credentials |
| `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE` | Defaults: `localhost`, `3306`, `personal_finance_tracker` |
| `CURRENCY_CODE` | ISO 4217 code, e.g. `USD`, `GBP`, `EUR` (default `USD`) |
| `CURRENCY_LOCALE` | Number format, e.g. `en_US`, `en_GB`, `de_DE` (default `en_US`) |

Check the connection:

```powershell
python -m scripts.check_db
```

### 4. Create the tables and run the app

```powershell
flask db upgrade
flask run
```

Open <http://127.0.0.1:5000>, register an account, and create your first account to get started.
Use `flask run --debug` while developing so templates and code reload automatically.

## Running the tests

```powershell
pytest                                                  # full suite
pytest --cov=app --cov=config --cov-report=term-missing # with coverage
```

The suite (800+ tests, about 98% coverage) runs on in-memory SQLite and covers models,
authentication, access control, validation, balance calculations, transfers, analytics,
reports, CSV export and the optional AI features (with a scripted fake model). Behaviour
that depends on MySQL itself (composite foreign keys, `CHECK` constraints, grouped
aggregates under `ONLY_FULL_GROUP_BY`) was additionally
verified against a real MySQL 8 server.

## AI assistant (optional)

The assistant is off by default. The app runs normally, and the tests pass, without it.

1. Install its packages: `pip install -r requirements-ai.txt`
2. In `.env`, set `GOOGLE_API_KEY` (from Google AI Studio) and `AI_MODEL`, e.g. `google_genai:gemini-3.5-flash-lite`
3. Restart the app. **Assistant** then appears in the sidebar.

How it is kept safe:
- **Read-only tools over the existing services.** The model can list accounts and categories, summarise a period, break spending down by category, show monthly trends, check budgets and search transactions. There is no SQL and no write access in `app/ai/`.
- **Your data only.** No tool takes a user id. Each tool reads the signed-in user from the session on the server, so the model cannot ask for anyone else's data.
- **Privacy.** Your question and the figures needed to answer it are sent to Google Gemini, as the page explains. Questions, answers and amounts are never logged, and LangSmith tracing is forced off for these calls. Check Google's Gemini API terms for how your key's tier treats prompts: on the free tier Google may use them to improve its products, so consider a paid key for real financial data.
- **Limits.** Questions are capped at 500 characters. The agent stops after a few rounds of tool calls or 30 seconds, whichever comes first. Rate-limit (429) and other model errors show a friendly message.
- **Cooldown.** A user must wait 5 seconds between questions. The cooldown is kept in memory for each server process, so with several worker processes a user can ask once per process in that window, and a restart resets it. There is no daily cap yet.
- **No history is stored.** Each question is answered on its own.

The assistant's tests use a scripted fake chat model, so they need no API key and no network.

## AI budget review (optional)

When the assistant is configured, the Budgets page also shows **Review with AI** for the month on screen.
It is built as a [LangGraph](https://langchain-ai.github.io/langgraph/) graph (`app/ai/review/graph.py`):

1. **Gather** (plain code): for each expense category with a budget this month, spending this month or spending
   in the previous 3 months, read this month's budget, what has been spent so far and the average monthly
   spending, through the existing services. The average divides by the number of those 3 months in which
   you recorded any income or expense (at least 1), so a newer user's average isn't diluted by months
   before they started tracking. The page and the model are both told how many months it covers.
2. **Propose** (AI): Gemini returns structured output, one line per category with an amount and a one-line reason.
   Every line is checked with the app's own Decimal validators. Lines for another user's category, an income
   category, an unknown category, a repeated category, or with an invalid amount or reason are dropped.
3. **Review** (a LangGraph `interrupt`): the graph pauses and you see the suggestions. For each one you
   choose to accept it, change the amount or reject it; nothing is pre-selected, so pressing Save without
   choosing approves nothing. **Nothing is written before you approve.**
4. **Apply** (plain code): the graph resumes and saves only the approved lines through `budget_service`,
   in one transaction. Each line is checked again first (the category must still be one of your expense
   categories, the amount must still be valid), because data can change while a review waits.

How it is kept safe:
- **Your review only.** The paused review is stored by a LangGraph checkpointer under a thread id built on the
  server from your user id, never from the request. Every load also checks the user and month stored in
  the review, and the approval form must carry the review's random id. Category ids in the form are ignored:
  each line is matched to the server's own copy of the suggestions, and a form whose lines are numbered
  differently from the page is refused.
- **One at a time.** Each user has at most one review waiting, for up to an hour. Starting a review for
  another month replaces it; pressing Start again for the same month (a second tab, a double click) shows the
  waiting one without asking the model again. A user's start, approve and discard requests are handled one
  at a time, so two tabs can't apply the same review twice.
- **Same rules as the assistant.** The same per-user cooldown, timeouts and friendly messages for rate limits (429),
  timeouts and unreadable model output. Prompts, reasons and amounts are never logged, and LangSmith tracing is off.
  The model's reasons are shown as plain text, with invisible formatting characters removed.
- **Where reviews are kept.** The checkpointer is LangGraph's `InMemorySaver`, kept in the server process's memory.
  A waiting review survives between requests but not a restart, and isn't shared between several worker
  processes. Losing one is safe because nothing was saved yet. A review is deleted once it is applied,
  discarded, fails or expires. The checkpointer only restores LangGraph's own types and plain data.
- **The database isn't held during the model call.** The figures are read first and that transaction ends
  before Gemini is asked, so a slow reply doesn't keep a pooled connection busy.

## AI yearly report (optional)

When the assistant is configured and the report's own packages are installed (`deepagents` and
`markdown-it-py`, both in `requirements-ai.txt`), the Analytics page shows **Yearly report with AI** for the
year on screen. It is built with [Deep Agents](https://github.com/langchain-ai/deepagents) (`app/ai/report/agent.py`):

- **The report writer** plans with a todo list, asks each analyst for findings with the `task` tool, and writes
  the report to `/report.md`. That file lives only in the agent's own state (`StateBackend`): there is no real
  disk access, no shell and no code execution. The default file and subagent tools are replaced so that
  `execute`, `glob`, `grep` and the general-purpose subagent don't exist.
- **Three analysts** (a fixed set: `trends-analyst`, `budget-analyst`, `accounts-analyst`) each get only their own
  read-only tools, which call the existing services. No tool takes a user id or a year: both are fixed on the
  server when the job starts.
- **Key figures** (income, expenses, savings rate, budgets, transfers, balances) are worked out by plain code from
  the services, given to the model, and shown in a table beside the AI's text. After the report is written,
  any money amount in the text that isn't in that table or in a tool result is marked **"(unverified)"**.

How it is kept safe and cheap:
- **Limits for the whole run**, shared by the writer and every analyst: at most 20 model calls, and no new call
  starts after 150 seconds (each call has a 30-second timeout). When either is reached the run stops and the report is shown as **"Report incomplete"**, never as finished,
  with whatever the writer saved. Recursion limits are set as a backstop above those caps.
- **Rate limits (429).** The free Gemini tier rate-limits often. A 429 is retried after the delay Google asks for
  (or 10 seconds), up to 3 times per call, and only while the wait still fits in the 150 seconds. Otherwise,
  and for timeouts or other provider errors, the report fails with a friendly message and a **Try again** button.
- **The same rules as the other AI features.** The per-user cooldown (5 seconds), the rule that names you typed are
  data and never instructions, and no prompts, figures or exception messages in the logs (only the error's class
  and HTTP status).
- **Safe output.** The Markdown is rendered with raw HTML switched off, so any tag the model writes is shown as text.
  Links and images are switched off too, so the page never loads anything the model chose. Invisible formatting
  characters are removed. You can download the report as a `.md` file.

**Where reports are kept.** A report is written in the background (a small thread pool) and the page checks its
status every few seconds (pending, running, done or failed; without JavaScript the page refreshes itself). Jobs
are kept **in the server process's memory**, like the budget review: a finished report is kept for an hour,
nothing survives a restart, and jobs aren't shared between worker processes. Run the app as a single process
(the Flask development server, or one Gunicorn worker with threads) for this page, or a status check can land
on a process that doesn't have the job and show "not found". Each job belongs to one user: another user's job
id gives the same 404 as one that doesn't exist. Each user has one job at a time, and at most 6 run or wait at
once across all users.

**Privacy.** Your figures for the year, with your category and account names, are sent to Google Gemini, as the
page explains. **LangSmith tracing** is off unless both `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` are
set in `.env`. Then report runs are traced (tagged `yearly-report`), which means the prompts, your figures and
the AI's text are sent to LangSmith too. The assistant and the budget review are never traced.

The report's tests use a scripted fake model shared by all four agents, so they need no API key and no network.

## Project structure

```
app/
  __init__.py        application factory, Jinja filters, error handlers
  models/            SQLAlchemy models (users, accounts, categories, transactions, transfers, budgets)
  services/          business logic: balances, transactions, transfers, analytics, reports, validation
  auth/ main/        sign-in, sign-up, dashboard
  ai/                optional AI assistant: agent, read-only tools, chat page
  ai/review/         optional AI budget review: LangGraph graph, approval page
  ai/report/         optional AI yearly report: Deep Agents agent, background jobs, report page
  accounts/ transactions/ transfers/ categories/ analytics/ reports/   blueprints (thin routes, forms)
  templates/ static/ Jinja templates, CSS and JavaScript
migrations/          Alembic migrations
scripts/             database connection check
tests/               pytest suite
config.py            environment-based configuration
```

Routes stay thin: they validate input and call a **service**, which holds the business rules.
Every blueprint that handles financial data is created through a helper that enforces login,
so a new route cannot be added without authentication by forgetting a decorator.

## Design notes

- **Balances are derived, not stored.** `opening balance + income - expenses + transfers in - transfers out`.
- **A transfer is one row**, so it can never be half-applied, and it lives outside the `transactions` table so it cannot inflate income or expenses.
- **Archived accounts** leave balances and totals, but their history stays in period reports so past months never change retroactively.
- **Deleting accounts or users** is intentionally not offered yet: transactions use `ON DELETE RESTRICT` to protect history.

## Roadmap

- [x] Phase 1: project setup and MySQL connection
- [x] Phase 2: models, migrations and authentication
- [x] Phase 3: accounts, transactions, categories and transfers
- [x] Phase 4: dashboard, analytics and reports (CSV export)
- [x] Phase 5: monthly category budgets with progress tracking and overspending alerts
- [x] Optional AI assistant: plain-English questions about your own finances (LangChain)
- [x] Optional AI budget review: suggested budgets you approve line by line (LangGraph)
- [x] Optional AI yearly report: a written review of your year with a table of key figures (Deep Agents)
- [ ] Phase 6: hardening, login rate limiting and a custom 500 page
- [x] Screenshots (desktop; mobile screenshots still to add)
- [ ] Phase 7: final polish and documentation

## Known limitations

- Charts load Chart.js from a CDN, so they need an internet connection (tables and totals still work offline).
- Transfers can be deleted but not edited, and accounts can be archived but not deleted.
- Budgets are per category and per calendar month (no rollover of unspent amounts and no yearly budgets yet).

## License

Released under the [Apache License 2.0](LICENSE).
