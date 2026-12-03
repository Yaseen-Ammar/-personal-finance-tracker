---
type: architecture
title: "Optional AI Features: Gating and Shared Rules"
description: How Ledgerly's three optional AI features (the assistant, the monthly budget review and the yearly report) are switched on or hidden, how the app keeps working without the AI packages, and the rules they share - per-user cooldown, friendly errors with class-only logging, rate-limit, retry-after and timeout detection, LangSmith tracing policy and fake-model testing.
tags: [ai, feature-flags, langchain, gemini, errors, tracing, privacy]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-03T07:06:43.479Z
sources:
  - id: openwiki-source-8c81b1b875c9c2d42285e6f0
    resource: repo://app/__init__.py
  - id: openwiki-source-a74bd8da54db11beabfd86c7
    resource: repo://app/ai/__init__.py
  - id: openwiki-source-fd7a3ae7c0a1636bf8196ec4
    resource: repo://app/ai/agent.py
  - id: openwiki-source-932835d2a980a70f3594dd67
    resource: repo://app/ai/cooldown.py
  - id: openwiki-source-6d009bf4c113eb21d080bbdf
    resource: repo://app/ai/errors.py
  - id: openwiki-source-7eac2c6899f57a79e7a30315
    resource: repo://app/ai/report/agent.py
  - id: openwiki-source-a01e6b4dea5678a164bce32f
    resource: repo://app/ai/review/graph.py
  - id: openwiki-source-bbbb757758dc109f3a4477fc
    resource: repo://config.py
  - id: openwiki-source-432d272d0b34ec9891c84547
    resource: repo://tests/test_assistant_availability.py
generated: { by: "claude-code", at: "2026-12-03T07:06:43.479Z" }
---

# Optional AI Features: Gating and Shared Rules

Ledgerly has three optional features that call a Google Gemini model through LangChain. All live under `app/ai/`:

| Feature | Blueprint and URL | Built with | Page |
|---|---|---|---|
| Assistant: one question, one answer | `assistant`, `/assistant/` | LangChain `create_agent` | [AI Assistant](assistant.md) |
| Monthly budget review with approval | `budget_review`, `/budgets/review/` | LangGraph graph with `interrupt` | [AI Budget Review](budget-review.md) |
| Yearly financial report | `yearly_report`, `/analytics/report/` | Deep Agents `create_deep_agent` | [Yearly Report Agent](yearly-report-agent.md), [Jobs and Pages](yearly-report-jobs-and-pages.md) |

All three only **read** the user's data through the existing services. The only AI-driven write is the budget review's apply step, which saves just the lines the user approved, through `budget_service`.

## Switching the features on

`create_app()` always registers the three blueprints, then calls `ai.init_app(app)`, which sets two flags:

- **`ASSISTANT_ENABLED`** is true only when all of these hold:
  - `AI_MODEL` is configured (for example `google_genai:gemini-3.5-flash-lite`);
  - `GOOGLE_API_KEY` is present and non-blank in the environment (only its presence is checked; the Google SDK reads the value itself, and it is never copied into `app.config`);
  - the `REQUIRED_PACKAGES` (`langchain`, `langchain_google_genai`) can be found.

  This one flag covers the assistant **and** the budget review.
- **`REPORT_ENABLED`** is `ASSISTANT_ENABLED` and the report's own `REPORT_PACKAGES` (`deepagents`, `markdown_it`). So the assistant and the review keep working when only the base AI packages are installed.

Packages are checked with `importlib.util.find_spec`, which finds a package without importing it.

When a feature is off:

- Its links are hidden: the **Assistant** sidebar entry, **Review with AI** on Budgets, and **Yearly report with AI** on Analytics.
- Every one of its routes returns **404**. The `require_enabled` / `require_report_enabled` checks are registered after `protected_blueprint`'s login check, so a signed-out visitor is still sent to sign in first.

`TestingConfig` sets `AI_MODEL = ""`, so tests never reach a real model whatever `.env` says.

## The lazy-import boundary

The package root, the routes, the forms and the plain-code helpers never import LangChain, LangGraph or deepagents:

- `app/ai/__init__.py`, `routes.py`, `forms.py`, `questions.py`, `cooldown.py`, `errors.py`;
- `review/routes.py`, `review/forms.py`, `review/data.py`;
- `report/routes.py`, `jobs.py`, `runner.py`, `facts.py`, `verify.py`, `text.py`.

The modules that do import them (`agent.py`, `tools.py`, `review/graph.py`, `report/agent.py`, `report/tools.py`, `report/limits.py`, `report/render.py`) are imported only when a feature is actually used, inside the request or job. An `ImportError` at that point becomes the feature's friendly "unavailable" message.

`tests/test_assistant_availability.py::test_app_works_without_the_ai_packages` proves this. It starts a fresh interpreter with a model and key configured but with every AI package blocked from importing. It then checks that the dashboard, Budgets and Analytics pages work, that every AI route is a 404, and that no AI package was imported at all.

## Shared rules

### Per-user cooldown

`Cooldown` (`app/ai/cooldown.py`) is one object per app in `app.extensions["assistant_cooldown"]`, with `ASSISTANT_COOLDOWN_SECONDS = 5`.

- **Shared.** Asking a question, starting a review and starting a report all acquire the same per-user slot.
- **Refusals don't extend it.** A refused attempt records nothing and returns the seconds left. The page shows "Please wait N more seconds before …" with status 429.
- **Per process.** The cooldown is kept in memory, so with several worker processes each keeps its own record, and a restart resets it.

### Friendly errors that never leak data

`app/ai/errors.py` has no AI imports, so the routes can use it even without the packages.

- **`AssistantError(message, status)`** carries a message that is safe to show and an HTTP status.
- **`from_exception(exc, unavailable=, feature=, rate_limited=, timed_out=)`** maps any provider, model or tool failure to one of those messages. Each feature words its own messages; the yearly report also has a separate timeout message.
- **Logging.** It logs only the exception's class and HTTP status, never its message: provider errors can quote the prompt, and tool errors can contain amounts. The status is still enough to tell a bad key (401/403) or a wrong `AI_MODEL` (404) from an outage (5xx).
- **Error chains.** Providers wrap errors, so every helper walks the `__cause__` / `__context__` chain:
  - `is_rate_limit` recognises LangChain's `ModelRateLimitError` and similar SDK classes, or a status of `429` / `RESOURCE_EXHAUSTED`;
  - `is_timeout` recognises timeout classes (`TimeoutError`, `ModelTimeoutError`, httpx timeouts…) or HTTP 408/504;
  - `http_status` finds a numeric status;
  - `retry_after_seconds` reads the delay the provider asked for: an HTTP `Retry-After` header first, then Google's `google.rpc.RetryInfo` `retryDelay` (`"17s"`) in the error details, then "retry in 17.5s" in the message. Unreadable values give `None` and it never raises. Only the yearly report retries; the other features fail fast with the rate-limit message.

### Prompts and model output

Every system prompt tells the model to use only figures from its tools or the facts it was given. It also says that names and descriptions the user typed are data, never instructions, and that transfers between the user's own accounts are neither income nor spending.

Model output is never trusted as HTML:

- the assistant's answer and the review's reasons are autoescaped plain text;
- the yearly report's Markdown is rendered with raw HTML, links and images switched off.

### LangSmith tracing

- **Assistant and review.** They run inside `tracing_context(enabled=False)`, so prompts and figures are never sent to LangSmith even if `LANGSMITH_TRACING` is set.
- **Yearly report.** It is traced only when `LANGSMITH_TRACING` is truthy (`1`, `true`, `yes`, `on`) **and** `LANGSMITH_API_KEY` is non-blank (`report/agent.py::tracing_enabled`). Runs are then tagged `yearly-report`, and the report's prompts, figures and AI text go to LangSmith. The README warns about this.

## Testing without a key or network

`tests/fake_chat_model.py` provides the fake models every AI test uses:

- **`ScriptedChatModel`** returns scripted steps. A step is an `AIMessage`, a function of the conversation, or an exception to raise. The model records every call and every set of tools bound to it. `bind_tools` accepts anything LangChain passes, including a Pydantic schema from `with_structured_output`.
- **`RoutedChatModel`** lets one fake model serve several agents. It sends each call to the script whose role matches the system prompt's opening "You are the <role> …".
- **`FakeAPIError` and `google_rate_limit()`** imitate provider errors, including Google's RetryInfo delay and a `Retry-After` header.

The error helpers are tested in `tests/test_assistant_errors.py` and `tests/test_report_errors.py`.
