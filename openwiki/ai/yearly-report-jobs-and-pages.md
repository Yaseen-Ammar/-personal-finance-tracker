---
type: feature
title: "AI Yearly Report: Background Jobs, Pages and Safe Output"
description: How a yearly report runs as an in-memory background job owned by one user, the start, waiting, status and download routes under /analytics/report, year validation and refusals, the polling page with a no-JavaScript fallback, Markdown rendering with raw HTML, links and images disabled, and the operational limits of in-process jobs.
tags: [ai, yearly-report, background-jobs, polling, markdown, xss, isolation]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-03T07:06:43.479Z
sources:
  - id: openwiki-source-0718fc48fd4a30120170923f
    resource: repo://app/ai/report/jobs.py
  - id: openwiki-source-daaeef2d85a7a558d8ccebca
    resource: repo://app/ai/report/render.py
  - id: openwiki-source-25e75682e2a81b74a2c546bc
    resource: repo://app/ai/report/routes.py
  - id: openwiki-source-1a67604bbc347048b9c01700
    resource: repo://app/ai/report/text.py
  - id: openwiki-source-d5008a9d5f225c9edf821e9f
    resource: repo://app/static/js/report_status.js
  - id: openwiki-source-2338e8d06a0edbaf446fd876
    resource: repo://app/templates/yearly_report/job.html
  - id: openwiki-source-e9b5e3936a3fb005b816ce6a
    resource: repo://tests/test_report_jobs.py
  - id: openwiki-source-7d4a16d104b7d9953f7149e1
    resource: repo://tests/test_report_pages.py
  - id: openwiki-source-77bb4231bed03fbf59abd6ae
    resource: repo://tests/test_report_render.py
generated: { by: "claude-code", at: "2026-12-03T07:06:43.479Z" }
---

# AI Yearly Report: Background Jobs, Pages and Safe Output

Writing a report takes a minute or more: up to 20 model calls across four agents, as described in [AI Yearly Report: Deep Agent, Tools and Limits](yearly-report-agent.md). A request can't wait that long, so the page starts a **background job** and then polls its status. This page covers the jobs, the routes, how the result is shown and downloaded, and what that means for deployment. The feature flag and shared rules are on [Optional AI Features: Gating and Shared Rules](overview.md).

## Routes

Blueprint `yearly_report` (`app/ai/report/routes.py`, prefix `/analytics/report`), created with `protected_blueprint`, so login comes first. Then `require_report_enabled` makes every route a 404 unless both `ASSISTANT_ENABLED` and `REPORT_ENABLED` are true.

| Route | Does |
|---|---|
| `GET /?year=Y` | redirects (302) to the user's latest job if it is for year Y, otherwise shows the start page for Y. An invalid year flashes a warning and falls back to this year |
| `POST /start` | validates the posted `year`, then starts a job and redirects (303) to it |
| `GET /<job_id>` | the waiting, finished or failed page |
| `GET /<job_id>/status` | JSON `{"status", "incomplete", "message"}` for the polling script |
| `GET /<job_id>/download` | the finished report as `ledgerly-report-<year>.md` (`text/markdown; charset=utf-8`, attachment); 404 until the job is done |

The Analytics page links to `GET /?year=<year on screen>` only when both flags are on. Every report page passes `active_nav="analytics"`, so the sidebar keeps Analytics highlighted.

### Starting a report

`start()` checks things in this order, and the model is asked nothing until the last step:

1. **Year.** It must be ASCII digits (at most 4) and one of `analytics_service.year_choices(user)`: from the user's first activity, or this year, to next year. Anything else gives **400** with "Please choose a year from … to …". A blank year is invalid here, unlike the GET page.
2. **One job at a time.** If the user already has a pending or running job, it redirects (303) to that job with "already being written". This costs no cooldown.
3. **Cooldown.** It acquires the shared per-user cooldown; refused gives **429** "before starting another report".
4. **Something to report.** If `build_facts(...).has_activity` is false, it shows "There's nothing to report for Y yet" with status 200 and creates no job.
5. **Start.** `store.start(...)`. If too many jobs are active across all users (`ReportBusy`), it returns **503** with `REPORT_BUSY_MESSAGE`.

## The job store

`jobs.JobStore` lives in `current_app.extensions["yearly_report_jobs"]` and is created on first use by `get_store()`. It holds frozen `Job` snapshots:

- **Fields.** `id`, `user_id`, `year`, `status`, timestamps, and either a `Report` or a safe `error` message.
- **Lifecycle.** `pending` → `running` → `done` or `failed`. Every update replaces the stored job with a new one, so the store never changes a job in place.
- **Ids.** `secrets.token_urlsafe(16)`: 22 URL-safe characters, 128 random bits. The routes also check the id against `^[A-Za-z0-9_-]{22}$` before looking it up.
- **Ownership.** `get(job_id, user_id)` returns a job only when the id exists **and** belongs to that user. Another user's job id behaves exactly like one that doesn't exist (404). Non-string ids find nothing.
- **One per user.** Starting while the user's job is active returns it. Starting after it finished replaces it.
- **Global cap.** At most `MAX_ACTIVE_JOBS` (6) pending or running jobs across all users; beyond that `start` raises `ReportBusy`.
- **Thread pool.** Jobs run on a lazily created `ThreadPoolExecutor` with `WORKERS` (2) threads named `yearly-report`. Extra jobs wait as `pending`.
- **Expiry.** A finished job is forgotten `MAX_AGE_SECONDS` (one hour) after it finished. Active jobs are never forgotten.
- **Failures.** An `AssistantError` from the runner keeps its message. Any other exception is logged by class name only, and the job gets `REPORT_UNAVAILABLE_MESSAGE`, so an exception message holding financial data is never shown or logged.

A capped run still produces a report: the job is `done` with `report.incomplete` set. The status JSON then has `"incomplete": true`, and the page never presents the report as finished.

### Operational consequences

Jobs live only in the server process's memory, like the budget review's checkpointer:

- **No persistence.** A restart loses every job, including one being written.
- **Single process.** Jobs aren't shared between worker processes. The app must run as a single process for this page, such as the Flask server or one Gunicorn worker with threads. Otherwise a status check can land on a process that doesn't have the job and show "not found".
- **Development.** The debug reloader also restarts the process when code changes.

## The pages

`yearly_report/index.html`:

- explains what the AI does and that it runs in the background;
- says that the year's figures and names are sent to Google Gemini;
- posts `year` with a CSRF token;
- has a year picker.

`yearly_report/job.html` has three states:

- **Waiting.** A `role="status"` / `aria-live="polite"` message with `data-status-url`, and a "Check again" link. `app/static/js/report_status.js` polls the status URL, starting every 3 seconds and backing off to every 15. It reloads the page once the job is done or failed, and stops with a hint after 5 failed checks or 10 minutes. Without JavaScript, a `<noscript><meta http-equiv="refresh" content="10">` (in the base template's `head_extra` block) reloads the page instead.
- **Failed.** The safe error message in a `role="alert"` box, and a **Try again** form that posts the same year to `/start`.
- **Done.** The heading is "Yearly report: Y", with " (incomplete)" when capped, and receives focus.
  - An incomplete run shows a `role="alert"` box starting **Report incomplete.**, with the cap reason.
  - Unverified amounts get a note saying how many there are.
  - The key-figures table (`.facts-table`) has a hidden caption and row headers.
  - The AI's text sits in `.report-body`, followed by a **Download (.md)** button.

## Safe output

- **Rendering.** `render.render_markdown` uses markdown-it-py in CommonMark mode with `html=False` and `linkify=False`, tables enabled, and the `link`, `image`, `autolink`, `html_inline` and `html_block` rules disabled. Any tag the model writes is escaped and shown as text. A link or image stays as plain text, so the page never loads a URL the model chose. That matters because a prompt injection hidden in a transaction description could otherwise make the model write an image whose URL sends the user's figures to another site.
- **Cleaning.** Before rendering, `text.clean_body` has already removed invisible formatting and control characters, demoted top-level headings and capped the length.
- **Download.** `text.Report.markdown` is assembled by code, never by the model:
  1. the title, marked "(incomplete)" when capped;
  2. the incomplete notice;
  3. a "Written by AI on …" line;
  4. the unverified note;
  5. "Key figures for Y" with the facts table (pipes escaped);
  6. the cleaned, flagged body.

  The model's text is the only part it wrote.

## Tests

- `tests/test_report_jobs.py`: the status lifecycle with a manual executor; immutable snapshots; friendly versus unexpected failures (and that details aren't logged); Alice/Bob job isolation; random, URL-safe ids; odd ids; one active job per user; the global cap; expiry; and a real thread pool running with an app context.
- `tests/test_report_pages.py`:
  - 404 when switched off (even with the assistant on), login before the flag, and CSRF;
  - the start page, the waiting page (polling attributes, noscript refresh, Check again), the finished page, the status JSON and download headers;
  - failed and incomplete pages; HTML escaping in `.report-body`;
  - Bob getting 404 for Alice's job, status and download;
  - whole-amount isolation of report contents, malformed ids, the cooldown, the busy cap, invalid years and "nothing to report" without a model call.
- `tests/test_report_render.py`: escaping of raw HTML, links and images, no linkify, and escaped code blocks.
