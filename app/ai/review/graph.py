"""The monthly budget review as a LangGraph graph:

    START -> gather -> propose -> review (pauses for the user) -> apply -> END

* gather and apply are plain code over the existing services; only propose calls
  the model, and the model can't write anything.
* review pauses with interrupt(). The paused state is kept by a checkpointer, so
  the review survives between HTTP requests until the user approves or discards it.
* Each user has at most one review at a time. Its thread id is built here from the
  user's id, never taken from a request, and every load checks the user stored in
  the state as well. A review expires after REVIEW_MAX_AGE_SECONDS.
* Nothing is written before approval. apply re-checks every approved line, because
  data can change while a review waits, and saves them in one transaction.

Imported only when a review page is used, so the app runs without the AI packages.
"""
import logging
import secrets
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import TypedDict

from flask import current_app
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.errors import is_invalid_resume
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context
from pydantic import ValidationError

from app.ai.agent import load_chat_model
from app.ai.errors import (
    HTTP_OK,
    INVALID_OUTPUT_MESSAGE,
    NO_SUGGESTIONS_MESSAGE,
    NOTHING_TO_REVIEW_MESSAGE,
    REVIEW_FEATURE,
    REVIEW_UNAVAILABLE_MESSAGE,
    AssistantError,
    InvalidDecisions,
    ReviewNotFound,
    StaleReview,
    from_exception,
)
from app.extensions import db
from app.services import budget_service
from app.services.budget_service import SaveResult
from app.services.common import ServiceError
from app.services.periods import Month

from .data import approved_amounts, gather, validate_proposals
from .prompt import figures_message, system_prompt
from .schemas import BudgetProposals, ReviewDecisions

logger = logging.getLogger(__name__)

EXTENSION = "budget_review_graph"
REVIEW_NODE = "review"
REVIEW_MAX_AGE_SECONDS = 60 * 60  # an unanswered review is forgotten after an hour
RECURSION_LIMIT = 10  # four nodes in a straight line; this is only a safety net
MAX_CONCURRENCY = 1  # nodes share the request's database session
_LOCKS_GUARD = threading.Lock()


class ReviewState(TypedDict, total=False):
    """Plain values only: the checkpointer keeps them between requests."""

    user_id: int
    month: str  # "YYYY-MM"
    review_id: str  # random; the approval form must send it back
    started_at: int  # Unix time, for REVIEW_MAX_AGE_SECONDS
    categories: list[dict]  # data.CategoryFigures
    proposals: list[dict]  # data.Proposal
    dropped: int  # proposals that failed the checks
    approved: list[dict]  # [{category_id, amount}] chosen by the user
    result: dict  # SaveResult fields


@dataclass(frozen=True)
class PendingReview:
    review_id: str
    month: Month
    proposals: list[dict]
    dropped: int


class InvalidModelOutput(Exception):
    """The model's reply wasn't the structured output that was asked for."""


# ---- nodes -------------------------------------------------------------------------------------
def _month(state: ReviewState) -> Month:
    return Month(date.fromisoformat(f"{state['month']}-01"))


def _gather(state: ReviewState) -> dict:
    return {"categories": gather(state["user_id"], _month(state))}


def _propose(state: ReviewState) -> dict:
    # End gather's read-only transaction first, so the pooled database connection
    # isn't held while waiting for the model (up to about 30 seconds).
    db.session.rollback()
    figures = state["categories"]
    model = load_chat_model().with_structured_output(BudgetProposals, include_raw=True)
    output = model.invoke(
        [SystemMessage(system_prompt(date.today(), _month(state))), HumanMessage(figures_message(figures))]
    )
    parsed = output.get("parsed")
    if output.get("parsing_error") is not None or not isinstance(parsed, BudgetProposals):
        raise InvalidModelOutput
    proposals, dropped = validate_proposals([p.model_dump() for p in parsed.proposals], figures)
    if dropped:
        logger.info("Budget review dropped %d unusable suggestion(s)", dropped)  # a count, never content
    return {"proposals": proposals, "dropped": dropped}


def _review(state: ReviewState) -> dict:
    # Pauses here. On resume LangGraph runs this node again from the top, and
    # interrupt() returns the user's decisions, checked against ReviewDecisions.
    answer = interrupt({"review_id": state["review_id"]}, response_schema=ReviewDecisions)
    if not _same_review(answer.review_id, state["review_id"]):
        raise StaleReview
    lines = [line.model_dump() for line in answer.lines]
    return {"approved": approved_amounts(state["proposals"], lines)}


def _apply(state: ReviewState) -> dict:
    amounts = {line["category_id"]: line["amount"] for line in state["approved"]}
    result = budget_service.save_budget_amounts(state["user_id"], _month(state), amounts)
    return {"result": {"created": result.created, "updated": result.updated, "skipped": result.skipped}}


def _after_gather(state: ReviewState) -> str:
    return "propose" if state.get("categories") else END


def _after_propose(state: ReviewState) -> str:
    return REVIEW_NODE if state.get("proposals") else END


def build_graph(checkpointer: InMemorySaver):
    builder = StateGraph(ReviewState)
    builder.add_node("gather", _gather)
    builder.add_node("propose", _propose)
    builder.add_node(REVIEW_NODE, _review)
    builder.add_node("apply", _apply)
    builder.add_edge(START, "gather")
    builder.add_conditional_edges("gather", _after_gather, ["propose", END])
    builder.add_conditional_edges("propose", _after_propose, [REVIEW_NODE, END])
    builder.add_edge(REVIEW_NODE, "apply")
    builder.add_edge("apply", END)
    return builder.compile(checkpointer=checkpointer)


# ---- the shared checkpointer, graph and per-user locks -----------------------------------------
@dataclass(frozen=True)
class _Shared:
    checkpointer: InMemorySaver
    graph: object
    user_locks: dict  # user id -> threading.RLock


def _shared() -> _Shared:
    """One checkpointer and compiled graph per app, created on first use.

    InMemorySaver keeps paused reviews in this process's memory: they survive
    between requests, not a restart, and aren't shared between worker processes
    (like the assistant's cooldown). Losing one is safe: nothing was saved yet.
    The serializer only revives LangGraph's own types; the state is plain data.
    """
    shared = current_app.extensions.get(EXTENSION)
    if shared is None:
        checkpointer = InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=None))
        shared = current_app.extensions.setdefault(
            EXTENSION, _Shared(checkpointer, build_graph(checkpointer), {})
        )
    return shared


def get_checkpointer() -> InMemorySaver:
    return _shared().checkpointer


def get_graph():
    return _shared().graph


def _user_lock(user_id: int) -> threading.RLock:
    """Serialises one user's start, load, apply and discard (two tabs, a double submit).
    Re-entrant, because those functions call each other."""
    locks = _shared().user_locks
    with _LOCKS_GUARD:
        return locks.setdefault(int(user_id), threading.RLock())


def _now() -> float:
    return time.time()


def thread_id(user_id: int) -> str:
    """One review per user at a time. Built from the signed-in user's id only."""
    return f"budget-review:user-{int(user_id)}"


def _config(user_id: int) -> dict:
    return {
        "configurable": {"thread_id": thread_id(user_id)},
        "recursion_limit": RECURSION_LIMIT,
        "max_concurrency": MAX_CONCURRENCY,
    }


def _run(value, user_id: int) -> dict:
    # Never send prompts or financial data to a tracing service, even if
    # LANGSMITH_TRACING happens to be set. "sync": the pause is saved before returning.
    with tracing_context(enabled=False):
        return get_graph().invoke(value, config=_config(user_id), durability="sync")


def _same_review(given: object, expected: str) -> bool:
    return isinstance(given, str) and secrets.compare_digest(given.encode(), expected.encode())


def _forget(user_id: int) -> None:
    get_checkpointer().delete_thread(thread_id(user_id))


def _waiting_values(user_id: int) -> dict | None:
    """The state of the user's paused review, if there is one. Forgets an expired one."""
    snapshot = get_graph().get_state(_config(user_id))
    if snapshot.next != (REVIEW_NODE,) or not snapshot.interrupts:
        return None
    values = snapshot.values
    if values.get("user_id") != user_id:
        logger.warning("Ignored a budget review whose state names a different user")
        return None
    if _now() - values.get("started_at", 0) > REVIEW_MAX_AGE_SECONDS:
        _forget(user_id)
        return None
    return values


# ---- what the routes call ----------------------------------------------------------------------
def start_review(user_id: int, month: Month) -> PendingReview:
    """Gather, ask the model and pause for approval. Raises AssistantError (safe to
    show) when there is nothing to approve.

    A review already waiting for this month is returned as it is, so a second tab
    or a double click asks the model nothing. One waiting for another month is
    replaced: each user has at most one review at a time.
    """
    with _user_lock(user_id):
        waiting = pending_review(user_id, month)
        if waiting is not None:
            return waiting
        _forget(user_id)
        first = {
            "user_id": user_id,
            "month": month.param,
            "review_id": secrets.token_urlsafe(16),
            "started_at": int(_now()),
        }
        try:
            state = _run(first, user_id)
        except Exception as exc:  # model, provider or data failure: friendly message, class logged
            _forget(user_id)
            raise _friendly(exc) from None
        pending = pending_review(user_id, month)
        if pending is None:
            _forget(user_id)
            message = NO_SUGGESTIONS_MESSAGE if state.get("categories") else NOTHING_TO_REVIEW_MESSAGE
            raise AssistantError(message, HTTP_OK)
        return pending


def pending_review(user_id: int, month: Month) -> PendingReview | None:
    """The user's review of `month` that is waiting for approval, if there is one."""
    with _user_lock(user_id):
        values = _waiting_values(user_id)
    if values is None or values.get("month") != month.param:
        return None
    return PendingReview(
        review_id=values["review_id"],
        month=month,
        proposals=list(values["proposals"]),
        dropped=values.get("dropped", 0),
    )


def resume_review(
    user_id: int, month: Month, review_id: object, lines: Iterable[Mapping]
) -> SaveResult:
    """Resume the paused review with the user's decisions and save the approved lines.

    ReviewNotFound / StaleReview / InvalidDecisions leave the review as it was.
    """
    with _user_lock(user_id):
        pending = pending_review(user_id, month)
        if pending is None:
            raise ReviewNotFound
        if not _same_review(review_id, pending.review_id):
            raise StaleReview
        decisions = {"review_id": pending.review_id, "lines": [dict(line) for line in lines]}
        try:
            state = _run(Command(resume=decisions), user_id)
        except ValidationError as exc:
            if is_invalid_resume(exc):
                raise InvalidDecisions from None  # nothing was saved; still waiting
            _forget(user_id)
            raise _unavailable(exc) from None
        except ServiceError:
            _forget(user_id)  # the save was rolled back
            raise
        except Exception as exc:
            _forget(user_id)
            raise _unavailable(exc) from None
        _forget(user_id)
        return SaveResult(**state["result"])


def discard_review(user_id: int, month: Month) -> bool:
    """Forget the user's review of `month`. False if none was waiting; a review
    waiting for another month is kept."""
    with _user_lock(user_id):
        if pending_review(user_id, month) is None:
            return False
        _forget(user_id)
        return True


def _unavailable(exc: Exception) -> AssistantError:
    return from_exception(exc, unavailable=REVIEW_UNAVAILABLE_MESSAGE, feature=REVIEW_FEATURE)


def _friendly(exc: Exception) -> AssistantError:
    if isinstance(exc, InvalidModelOutput):
        logger.warning("Budget review got a model reply that wasn't the requested structure")
        return AssistantError(INVALID_OUTPUT_MESSAGE)
    return _unavailable(exc)
