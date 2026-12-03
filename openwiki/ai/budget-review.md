---
type: feature
title: AI Budget Review With Human Approval
description: The optional monthly budget review is a LangGraph graph (gather, propose, review interrupt, apply) in which the model only suggests budgets and the user approves, edits or rejects each line before anything is saved. Covers the in-memory checkpointer, per-user thread ids and locks, validation of model proposals and approved lines, the approval form and the one-transaction save.
tags: [ai, budgets, langgraph, human-in-the-loop, interrupt, checkpointer]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-03T07:06:43.479Z
sources:
  - id: openwiki-source-074ed1539acf3abe08310e15
    resource: repo://app/ai/review/data.py
  - id: openwiki-source-bb2e7a230bf624f8b4814603
    resource: repo://app/ai/review/forms.py
  - id: openwiki-source-a01e6b4dea5678a164bce32f
    resource: repo://app/ai/review/graph.py
  - id: openwiki-source-b08ab1087ccf12e05ece01a8
    resource: repo://app/ai/review/routes.py
  - id: openwiki-source-8e15406587ebaadbb682b35b
    resource: repo://app/services/budget_service.py
generated: { by: "claude-code", at: "2026-12-03T07:06:43.479Z" }
---

# AI Budget Review With Human Approval

When the AI features are on, the Budgets page shows **Review with AI** for the month on screen. The review asks the model for a suggested budget per expense category, with a one-line reason. The user then decides, line by line, what to save. **Nothing is written before the user approves.** The shared gating, cooldown and error rules are on [Optional AI Features: Gating and Shared Rules](overview.md); the budget rules themselves are on [Monthly Category Budgets](../domain/budgets.md).

## Routes

Blueprint `budget_review` (`app/ai/review/routes.py`, prefix `/budgets/review`). The month comes from `?year=&month=`, parsed like the Budgets page; an invalid month falls back to the current one with a warning.

| Route | Does |
|---|---|
| `GET /` | shows the review waiting for this month, or a start page |
| `POST /start` | acquires the shared per-user cooldown, then runs the graph up to the pause |
| `POST /apply` | validates the approval form and resumes the graph |
| `POST /discard` | forgets the waiting review |

`graph.py` (and with it LangGraph) is loaded with `importlib` only when a page is used, so the module loads without the AI packages. All pages use `active_nav="budgets"`, so the sidebar keeps Budgets highlighted.

## The graph

```
START -> gather -> propose -> review (interrupt) -> apply -> END
            \-> END (nothing to review)   \-> END (no usable proposals)
```

- **gather** (plain code, `data.gather`): for each of the user's expense categories that has a budget this month, spending this month, or spending in the previous `AVERAGE_MONTHS` (3) months, it reads this month's limit and spending from `budget_service.summarize` and the history from `analytics_service.category_totals`. The average divides by `history_months`: the number of those earlier months in which the user recorded any income or expense, at least 1. A newer user's average isn't diluted by months before they started tracking. Money is kept as 2-dp strings, because the state must be plain data.
- **propose** (the only model call): first `db.session.rollback()` ends gather's read transaction, so the pooled connection isn't held while the model thinks. It then calls `load_chat_model().with_structured_output(BudgetProposals, include_raw=True)`. A reply that doesn't parse into the schema raises `InvalidModelOutput`, which becomes "couldn't be read". `validate_proposals` keeps a proposal only if:
  - its `category_id` is one of the gathered categories (so another user's, an income or an unknown category never gets through);
  - its amount passes `validate_amount` (exact `Decimal`, positive, at most 2 dp, no floats);
  - its reason is usable: whitespace collapsed, invisible formatting characters removed, control characters refused, at most 160 characters;
  - its category wasn't already proposed.

  Only the count of dropped lines is logged, never their content.
- **review**: `interrupt({"review_id": ...}, response_schema=ReviewDecisions)` pauses the graph. On resume LangGraph validates the value against `ReviewDecisions`; a malformed resume is recognised with `is_invalid_resume` and leaves the review paused. The node also re-checks the review id with `secrets.compare_digest`, then turns the decisions into amounts (`approved_amounts`): accept gives the proposed amount, edit gives the user's amount, reject gives nothing. Only proposed categories count, and only the first decision for each.
- **apply** (plain code): calls `budget_service.save_budget_amounts`, which checks every line again (the category must still be one of the user's expense categories, the amount must still pass validation), updates or creates budgets, and commits once. Lines that fail are skipped and counted. The page reports "Saved N budgets (x new, y updated)" plus any skipped lines.

## State, ownership and concurrency

- **Checkpointer.** One `InMemorySaver` and compiled graph per app, created lazily in `current_app.extensions["budget_review_graph"]`. Its serializer is `JsonPlusSerializer(allowed_msgpack_modules=None)`, so a checkpoint can only revive LangGraph's own types; the state itself is plain data. Paused reviews survive between requests but not a restart, and aren't shared between worker processes. Losing one is safe because nothing was saved.
- **One review per user.** The thread id is `budget-review:user-<id>`, built from the signed-in user's id, never from the request. Every load also checks that the `user_id` stored in the state matches, and ignores (with a warning log) a thread that names another user.
- **Expiry and replacement.** A review older than `REVIEW_MAX_AGE_SECONDS` (one hour) is forgotten when loaded. Starting a review for the same month returns the waiting one without calling the model again. Starting one for another month replaces it.
- **Per-user lock.** `start_review`, `pending_review`, `resume_review` and `discard_review` run under a re-entrant per-user lock, so two tabs or a double submit can't apply the same review twice.
- **Durability.** The graph is invoked with `durability="sync"`, so the pause is saved before the request returns. Tracing is forced off with `tracing_context(enabled=False)`.
- **Cleanup.** The thread is deleted after a successful apply, a discard, a failed start or a failed save.

## The approval form

`ReviewForm.for_review(n)` builds a form with exactly one line per proposal:

- **Explicit choice.** Each line has an `accept` / `edit` / `reject` radio with **no default**, so pressing Save without choosing approves nothing.
- **Amount box.** It is validated only when "Change the amount" is chosen; anything typed there otherwise is ignored.
- **Line numbering.** `lines_in_order` refuses a post whose lines aren't numbered `lines-0 … lines-(n-1)`. WTForms would otherwise renumber lines posted under other numbers, and digits like "²" would crash `int()`.
- **Category ids.** `decisions()` takes each category id from the server's own copy of the proposals, matched by position. Ids in the form are ignored.
- **Review id.** The form carries the review's random id. A different id, or a review another request finished meanwhile, gives "These suggestions changed…" or "nothing waiting".

The template prints category names and reasons through Jinja autoescaping as plain text.

## Errors

Failures go through `from_exception(..., unavailable=REVIEW_UNAVAILABLE_MESSAGE, feature="Budget review")`, which logs only the class and status. "Nothing to review" and "no usable suggestions" are returned with status 200 as information, not errors. A `ServiceError` raised while saving rolls the save back and ends the review.

## Tests

- `tests/test_budget_review_graph.py`: pausing before any save; plain-data state; accept, edit and reject; re-checks at apply; invalid and cross-user proposals dropped; one review per user; thread-id and stored-user checks; expiry; the per-user lock; releasing the DB connection before the model call; the safe serializer; tracing off; and class-only logging.
- `tests/test_budget_review_pages.py`: 404 when switched off, login and CSRF, escaping, form edge cases (no default choice, ignored amounts, line renumbering, ids from the form ignored, double submits), Bob never seeing Alice's review, the shared cooldown and friendly failures.
- `tests/test_budget_review_data.py`: `gather`, the average window and `validate_proposals` rules.
