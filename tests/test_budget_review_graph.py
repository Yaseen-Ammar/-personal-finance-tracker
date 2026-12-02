"""The budget review graph, driven by a scripted fake model (no key, no network)."""
import json
from datetime import date
from decimal import Decimal

import pytest

pytest.importorskip("langgraph")

from langchain_core.messages import HumanMessage, SystemMessage  # noqa: E402

from app.ai.errors import (  # noqa: E402
    HTTP_OK,
    INVALID_OUTPUT_MESSAGE,
    NO_SUGGESTIONS_MESSAGE,
    NOTHING_TO_REVIEW_MESSAGE,
    RATE_LIMIT_MESSAGE,
    REVIEW_UNAVAILABLE_MESSAGE,
    AssistantError,
    InvalidDecisions,
    ReviewNotFound,
    StaleReview,
)
from app.ai.review import graph as review_graph  # noqa: E402
from app.services.budget_service import SaveResult, create_budget  # noqa: E402
from app.services.category_service import create_category, delete_category  # noqa: E402
from app.models import FlowType  # noqa: E402

from .fake_chat_model import FakeAPIError, ScriptedChatModel, calls_tool, reply  # noqa: E402
from .review_data import (  # noqa: E402
    ALICE_BUDGETS_BEFORE,
    BOB_BUDGETS_BEFORE,
    BOB_ONLY_CATEGORY,
    JUNE_2026,
    budgets_of,
    build_alice,
    build_bob,
    cid,
)

D = Decimal


@pytest.fixture
def finances(seeded_user, seeded_other):
    build_alice(seeded_user)
    build_bob(seeded_other)
    return seeded_user, seeded_other


@pytest.fixture
def script(app, monkeypatch):
    """script(*steps): the review's model answers with these scripted steps."""

    def _script(*steps) -> ScriptedChatModel:
        model = ScriptedChatModel(steps=list(steps))
        monkeypatch.setattr(review_graph, "load_chat_model", lambda: model)
        return model

    return _script


def proposes(*lines):
    """One model reply with structured proposals: (category_id, amount, reason) tuples."""
    return calls_tool(
        "BudgetProposals",
        proposals=[{"category_id": c, "amount": a, "reason": r} for c, a, r in lines],
    )


def start(user):
    return review_graph.start_review(user.id, JUNE_2026)


def decide(proposals, *choices):
    """Decision lines in the order of the proposals: 'accept', 'reject' or ('edit', amount)."""
    lines = []
    for proposal, choice in zip(proposals, choices):
        decision, amount = (choice, None) if isinstance(choice, str) else choice
        lines.append({"category_id": proposal["category_id"], "decision": decision, "amount": amount})
    return lines


def thread_exists(user) -> bool:
    config = {"configurable": {"thread_id": review_graph.thread_id(user.id)}}
    return review_graph.get_checkpointer().get_tuple(config) is not None


@pytest.fixture
def alice_review(finances, script):
    """Alice has a paused review: Groceries -> 280.00, Dining Out -> 40.00."""
    alice, _ = finances
    script(proposes(
        (cid(alice, "Groceries"), "280.00", "You usually spend about 300.00 a month."),
        (cid(alice, "Dining Out"), "40.00", "About your 3-month average."),
    ))
    return start(alice)


# ---- pausing ----------------------------------------------------------------------------------
def test_the_review_pauses_before_anything_is_saved(finances, alice_review):
    alice, _ = finances
    assert [(p["name"], p["amount"]) for p in alice_review.proposals] == [("Groceries", "280.00"), ("Dining Out", "40.00")]
    assert alice_review.dropped == 0 and alice_review.month == JUNE_2026
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE
    again = review_graph.pending_review(alice.id, JUNE_2026)
    assert again == alice_review  # the pause is kept by the checkpointer, ready for the next request


def test_the_paused_state_is_plain_data(finances, alice_review):
    alice, _ = finances
    config = {"configurable": {"thread_id": review_graph.thread_id(alice.id)}}
    values = review_graph.get_graph().get_state(config).values
    assert json.loads(json.dumps(values)) == values
    assert values["month"] == JUNE_2026.param and isinstance(values["started_at"], int)


def test_the_model_gets_the_date_month_and_only_the_users_figures(finances, script):
    alice, _ = finances
    model = script(proposes((cid(alice, "Groceries"), "280.00", "Reason.")))
    start(alice)
    system, human = model.calls[0]
    assert isinstance(system, SystemMessage) and isinstance(human, HumanMessage)
    assert date.today().isoformat() in system.content and "June 2026" in system.content and "USD" in system.content
    assert "Groceries" in human.content and "300.00" in human.content and "33.34" in human.content
    for secret in (BOB_ONLY_CATEGORY, "12.34", "Salary", "3000.00", "999.00", "500.00"):
        assert secret not in human.content, secret


# ---- approving ------------------------------------------------------------------------------
def test_accepting_saves_the_proposed_amounts(finances, alice_review):
    alice, _ = finances
    result = review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))
    assert result == SaveResult(created=1, updated=1, skipped=0)
    assert budgets_of(alice) == {"Groceries": D("280.00"), "Dining Out": D("40.00"), "Transport": D("80.00")}


def test_editing_saves_the_users_amount(finances, alice_review):
    alice, _ = finances
    lines = decide(alice_review.proposals, ("edit", "199.99"), "reject")
    result = review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, lines)
    assert result == SaveResult(created=0, updated=1, skipped=0)
    assert budgets_of(alice) == {"Groceries": D("199.99"), "Transport": D("80.00")}


def test_rejecting_everything_saves_nothing(finances, alice_review):
    alice, bob = finances
    result = review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "reject", "reject"))
    assert result == SaveResult()
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE and budgets_of(bob) == BOB_BUDGETS_BEFORE


def test_the_review_is_forgotten_once_applied(finances, alice_review):
    alice, _ = finances
    review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "reject"))
    assert review_graph.pending_review(alice.id, JUNE_2026) is None
    assert not thread_exists(alice)
    with pytest.raises(ReviewNotFound):  # a second submit can't apply it again
        review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))


def test_invalid_decisions_are_refused_and_the_review_stays_paused(finances, alice_review):
    alice, _ = finances
    bad = [{"category_id": p["category_id"], "decision": "maybe", "amount": None} for p in alice_review.proposals]
    with pytest.raises(InvalidDecisions):
        review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, bad)
    assert review_graph.pending_review(alice.id, JUNE_2026) == alice_review
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE
    result = review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "reject"))
    assert result.saved == 1


@pytest.mark.parametrize("review_id", ["not-the-review", "", None, "ü-non-ascii"])
def test_a_stale_review_id_is_refused(finances, alice_review, review_id):
    alice, _ = finances
    with pytest.raises(StaleReview):
        review_graph.resume_review(alice.id, JUNE_2026, review_id, decide(alice_review.proposals, "accept", "accept"))
    assert review_graph.pending_review(alice.id, JUNE_2026) == alice_review
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


def test_lines_are_checked_again_when_approved(finances, script):
    """Data can change while the review waits: each line is re-validated when saved."""
    alice, _ = finances
    pets = create_category(alice.id, "Pets", FlowType.EXPENSE)
    create_budget(alice.id, JUNE_2026, pets.id, D("30.00"))
    script(proposes(
        (cid(alice, "Groceries"), "280.00", "Reason."),
        (pets.id, "35.00", "Reason."),
        (cid(alice, "Dining Out"), "40.00", "Reason."),
    ))
    pending = start(alice)
    delete_category(alice.id, pets.id)  # deleted while the review was waiting
    lines = decide(pending.proposals, "accept", "accept", ("edit", "-5"))
    result = review_graph.resume_review(alice.id, JUNE_2026, pending.review_id, lines)
    assert result == SaveResult(created=0, updated=1, skipped=2)
    assert budgets_of(alice) == {"Groceries": D("280.00"), "Transport": D("80.00")}


def test_starting_again_keeps_the_waiting_review(finances, alice_review, script):
    """A second Start for the same month (another tab, a double click) asks the model nothing."""
    alice, _ = finances
    model = script(proposes((cid(alice, "Transport"), "90.00", "Reason.")))
    assert start(alice) == alice_review
    assert model.calls == []


def test_one_review_at_a_time_a_new_month_replaces_the_waiting_one(finances, alice_review, script):
    alice, _ = finances
    july = JUNE_2026.shift(1)
    script(proposes((cid(alice, "Groceries"), "300.00", "Reason.")))
    newer = review_graph.start_review(alice.id, july)
    assert newer.month == july and newer.review_id != alice_review.review_id
    assert review_graph.pending_review(alice.id, JUNE_2026) is None
    with pytest.raises(ReviewNotFound):
        review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))
    assert review_graph.pending_review(alice.id, july) == newer
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


def test_discarding_another_month_keeps_the_waiting_review(finances, alice_review):
    alice, _ = finances
    assert review_graph.discard_review(alice.id, JUNE_2026.shift(1)) is False
    assert review_graph.pending_review(alice.id, JUNE_2026) == alice_review


def test_discarding_forgets_the_review(finances, alice_review):
    alice, _ = finances
    assert review_graph.discard_review(alice.id, JUNE_2026) is True
    assert review_graph.pending_review(alice.id, JUNE_2026) is None and not thread_exists(alice)
    with pytest.raises(ReviewNotFound):
        review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


# ---- what the model proposes ------------------------------------------------------------------
def test_invalid_and_cross_user_proposals_are_dropped(finances, script):
    alice, bob = finances
    groceries = cid(alice, "Groceries")
    script(proposes(
        (groceries, "280.00", "Kept."),
        (cid(bob, "Groceries"), "50.00", "Bob's category."),
        (cid(bob, BOB_ONLY_CATEGORY), "50.00", "Bob's category."),
        (cid(alice, "Salary"), "50.00", "An income category."),
        (999999, "50.00", "No such category."),
        (groceries, "1.00", "A duplicate."),
        (cid(alice, "Transport"), "0", "Zero."),
        (cid(alice, "Dining Out"), "12.345", "Three decimals."),
        (cid(alice, "Dining Out"), "40.00", "   "),
    ))
    pending = start(alice)
    assert [(p["name"], p["amount"], p["reason"]) for p in pending.proposals] == [("Groceries", "280.00", "Kept.")]
    assert pending.dropped == 8


def test_no_usable_proposals_means_no_review(finances, script):
    alice, bob = finances
    script(proposes((cid(bob, "Groceries"), "50.00", "Bob's category.")))
    with pytest.raises(AssistantError) as caught:
        start(alice)
    assert (caught.value.message, caught.value.status) == (NO_SUGGESTIONS_MESSAGE, HTTP_OK)
    assert review_graph.pending_review(alice.id, JUNE_2026) is None and not thread_exists(alice)
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE and budgets_of(bob) == BOB_BUDGETS_BEFORE


def test_nothing_to_review_never_calls_the_model(seeded_user, script):
    model = script()
    with pytest.raises(AssistantError) as caught:
        start(seeded_user)
    assert (caught.value.message, caught.value.status) == (NOTHING_TO_REVIEW_MESSAGE, HTTP_OK)
    assert model.calls == [] and not thread_exists(seeded_user)


@pytest.mark.parametrize(
    "step, message, status",
    [
        (FakeAPIError(429, "quota exceeded"), RATE_LIMIT_MESSAGE, 429),
        (TimeoutError("read timed out"), REVIEW_UNAVAILABLE_MESSAGE, 503),
        (FakeAPIError(500, "internal detail"), REVIEW_UNAVAILABLE_MESSAGE, 503),
        (reply("Here are my thoughts in prose."), INVALID_OUTPUT_MESSAGE, 503),
        (calls_tool("BudgetProposals", proposals=[{"category_id": 1, "amount": 12.5, "reason": "x"}]), INVALID_OUTPUT_MESSAGE, 503),
        (calls_tool("BudgetProposals", something_else=[]), INVALID_OUTPUT_MESSAGE, 503),
    ],
)
def test_model_failures_are_friendly_and_leave_nothing_behind(finances, script, step, message, status):
    alice, _ = finances
    script(step)
    with pytest.raises(AssistantError) as caught:
        start(alice)
    assert (caught.value.message, caught.value.status) == (message, status)
    assert review_graph.pending_review(alice.id, JUNE_2026) is None and not thread_exists(alice)
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


def test_tracing_is_off_even_when_langsmith_tracing_is_switched_on(finances, script):
    langsmith = pytest.importorskip("langsmith")
    from langsmith.utils import tracing_is_enabled

    alice, _ = finances
    seen = []

    def answer(_messages):
        seen.append(tracing_is_enabled())
        return proposes((cid(alice, "Groceries"), "280.00", "Reason."))

    script(answer)
    langsmith.configure(enabled=True)  # as if LANGSMITH_TRACING=true were set
    try:
        pending = start(alice)
        review_graph.resume_review(alice.id, JUNE_2026, pending.review_id, decide(pending.proposals, "accept"))
    finally:
        langsmith.configure(enabled=None)
    assert seen == [False]


# ---- isolation ------------------------------------------------------------------------------
def test_bob_cannot_see_or_resume_alices_review(finances, alice_review):
    alice, bob = finances
    assert review_graph.pending_review(bob.id, JUNE_2026) is None
    with pytest.raises(ReviewNotFound):
        review_graph.resume_review(bob.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))
    assert review_graph.pending_review(alice.id, JUNE_2026) == alice_review
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE and budgets_of(bob) == BOB_BUDGETS_BEFORE


def test_thread_ids_are_per_user(finances):
    """One waiting review per user at most, so memory use is bounded by the number of users."""
    alice, bob = finances
    assert review_graph.thread_id(alice.id) != review_graph.thread_id(bob.id)
    assert str(alice.id) in review_graph.thread_id(alice.id)


def test_a_thread_whose_state_names_another_user_is_ignored(finances, script):
    """Even if a thread under Bob's id somehow held Alice's review, Bob could not use it."""
    alice, bob = finances
    script(proposes((cid(alice, "Groceries"), "280.00", "Reason.")))
    bobs_thread = {"configurable": {"thread_id": review_graph.thread_id(bob.id)}}
    review_graph.get_graph().invoke(
        {"user_id": alice.id, "month": JUNE_2026.param, "review_id": "forged"}, bobs_thread, durability="sync"
    )
    assert review_graph.pending_review(bob.id, JUNE_2026) is None
    with pytest.raises(ReviewNotFound):
        review_graph.resume_review(bob.id, JUNE_2026, "forged", [{"category_id": cid(alice, "Groceries"), "decision": "accept"}])
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE and budgets_of(bob) == BOB_BUDGETS_BEFORE


# ---- failures while saving ---------------------------------------------------------------------
def test_a_failed_save_saves_nothing_and_ends_the_review(finances, alice_review, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    from app.extensions import db
    from app.services.common import ServiceError

    alice, _ = finances

    def failing_commit():
        raise SQLAlchemyError("disk full")

    monkeypatch.setattr(db.session, "commit", failing_commit)
    with pytest.raises(ServiceError, match="Something went wrong"):
        review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))
    monkeypatch.undo()
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE
    assert review_graph.pending_review(alice.id, JUNE_2026) is None and not thread_exists(alice)


def test_an_unexpected_failure_while_saving_is_friendly(finances, alice_review, monkeypatch):
    from app.services import budget_service

    alice, _ = finances

    def broken(*_args, **_kwargs):
        raise RuntimeError("internal detail 280.00")

    monkeypatch.setattr(budget_service, "save_budget_amounts", broken)
    with pytest.raises(AssistantError) as caught:
        review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))
    assert caught.value.message == REVIEW_UNAVAILABLE_MESSAGE
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE and not thread_exists(alice)


def test_the_review_node_itself_refuses_a_different_review_id(finances, alice_review):
    """Defence in depth: even a resume that skips resume_review's own check is refused."""
    from langgraph.types import Command

    alice, _ = finances
    config = {"configurable": {"thread_id": review_graph.thread_id(alice.id)}}
    lines = decide(alice_review.proposals, "accept", "accept")
    with pytest.raises(StaleReview):
        review_graph.get_graph().invoke(Command(resume={"review_id": "forged", "lines": lines}), config, durability="sync")
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


# ---- limits: expiry, locking, the connection pool, the checkpoint format ----------------------
def test_a_review_expires_and_is_forgotten(finances, alice_review, monkeypatch):
    alice, _ = finances
    started = review_graph._now()
    monkeypatch.setattr(review_graph, "_now", lambda: started + review_graph.REVIEW_MAX_AGE_SECONDS - 5)
    assert review_graph.pending_review(alice.id, JUNE_2026) == alice_review
    monkeypatch.setattr(review_graph, "_now", lambda: started + review_graph.REVIEW_MAX_AGE_SECONDS + 5)
    assert review_graph.pending_review(alice.id, JUNE_2026) is None and not thread_exists(alice)
    with pytest.raises(ReviewNotFound):
        review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


def test_the_users_review_is_locked_while_it_is_saved(finances, alice_review, monkeypatch):
    """Two requests at once (two tabs, a double submit) can't both apply the same review."""
    import threading

    from app.services import budget_service

    alice, bob = finances
    real_save = budget_service.save_budget_amounts
    locks = {"alice": review_graph._user_lock(alice.id), "bob": review_graph._user_lock(bob.id)}
    free = {}

    def probe():  # another thread, like a second request
        for name, lock in locks.items():
            free[name] = lock.acquire(blocking=False)
            if free[name]:
                lock.release()

    def save_while_probing(*args, **kwargs):
        worker = threading.Thread(target=probe)
        worker.start()
        worker.join()
        return real_save(*args, **kwargs)

    monkeypatch.setattr(budget_service, "save_budget_amounts", save_while_probing)
    review_graph.resume_review(alice.id, JUNE_2026, alice_review.review_id, decide(alice_review.proposals, "accept", "accept"))
    assert free == {"alice": False, "bob": True}  # only Alice's own review waits


def test_the_database_connection_is_released_before_the_model_call(finances, script, monkeypatch):
    """The model can take many seconds; a pooled connection mustn't be held meanwhile."""
    from app.extensions import db

    alice, _ = finances
    model = script(proposes((cid(alice, "Groceries"), "280.00", "Reason.")))
    in_transaction = []

    def load_model():
        in_transaction.append(db.session().in_transaction())
        return model

    monkeypatch.setattr(review_graph, "load_chat_model", load_model)
    start(alice)
    assert in_transaction == [False]


def test_the_checkpointer_never_revives_arbitrary_classes(app):
    from dataclasses import dataclass

    @dataclass
    class Gadget:
        value: int = 1

    serde = review_graph.get_checkpointer().serde
    assert serde.loads_typed(serde.dumps_typed(Gadget())) == {"value": 1}


def test_failures_are_logged_as_the_budget_review_without_details(finances, script, caplog):
    import logging

    alice, _ = finances
    script(FakeAPIError(500, "internal detail"))
    with caplog.at_level(logging.DEBUG), pytest.raises(AssistantError):
        start(alice)
    assert "Budget review request failed" in caplog.text
    assert "internal detail" not in caplog.text and "Assistant request failed" not in caplog.text
