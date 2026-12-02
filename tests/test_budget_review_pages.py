"""The budget review pages, end to end with a scripted fake model (no key, no network)."""
import logging
import re
import sys
from decimal import Decimal

import pytest

pytest.importorskip("langgraph")

from markupsafe import escape  # noqa: E402

from app.ai import COOLDOWN_EXTENSION  # noqa: E402
from app.ai.cooldown import Cooldown  # noqa: E402
from app.ai.errors import (  # noqa: E402
    INVALID_OUTPUT_MESSAGE,
    NOTHING_TO_REVIEW_MESSAGE,
    RATE_LIMIT_MESSAGE,
    REVIEW_UNAVAILABLE_MESSAGE,
    ReviewNotFound,
)
from app.ai.review import graph as review_graph  # noqa: E402
from app.ai.review.forms import EDIT_AMOUNT_MESSAGE  # noqa: E402
from app.models import FlowType  # noqa: E402
from app.services.budget_service import create_budget  # noqa: E402
from app.services.category_service import create_category  # noqa: E402

from .conftest import PASSWORD, login  # noqa: E402
from .fake_chat_model import FakeAPIError, ScriptedChatModel, calls_tool, reply  # noqa: E402
from .review_data import (  # noqa: E402
    ALICE_BUDGETS_BEFORE,
    BOB_BUDGETS_BEFORE,
    JUNE_2026,
    QUERY,
    budgets_of,
    build_alice,
    build_bob,
    cid,
)

D = Decimal
URL = "/budgets/review/"
START, APPLY, DISCARD = URL + "start", URL + "apply", URL + "discard"
SECRET_REASON = "secret-reason-marker"
# The review pages sit under Budgets in the sidebar.
BUDGETS_NAV_ACTIVE = re.compile(r'class="nav-link active"\s+aria-current="page"\s+href="/budgets/">Budgets</a>')


@pytest.fixture
def finances(seeded_user, seeded_other):
    build_alice(seeded_user)
    build_bob(seeded_other)
    return seeded_user, seeded_other


@pytest.fixture
def enabled(app):
    app.config["ASSISTANT_ENABLED"] = True


@pytest.fixture
def no_cooldown(app):
    app.extensions[COOLDOWN_EXTENSION] = Cooldown(0)


@pytest.fixture
def script(app, monkeypatch, enabled, no_cooldown):
    """script(*steps): turn the review on and answer with a scripted fake model."""

    def _script(*steps) -> ScriptedChatModel:
        model = ScriptedChatModel(steps=list(steps))
        monkeypatch.setattr(review_graph, "load_chat_model", lambda: model)
        return model

    return _script


def proposes(*lines):
    return calls_tool(
        "BudgetProposals",
        proposals=[{"category_id": c, "amount": a, "reason": r} for c, a, r in lines],
    )


@pytest.fixture
def alice_review(finances, script, alice_client):
    """Alice started a review: Groceries -> 280.00, Dining Out -> 40.00."""
    alice, _ = finances
    script(proposes(
        (cid(alice, "Groceries"), "280.00", f"You usually spend about $300 a month. {SECRET_REASON}"),
        (cid(alice, "Dining Out"), "40.00", "About your 3-month average."),
    ))
    response = alice_client.post(START, query_string=QUERY)
    assert response.status_code == 302
    return review_graph.pending_review(alice.id, JUNE_2026)


def page(client):
    return client.get(URL, query_string=QUERY)


def text(response) -> str:
    return response.get_data(as_text=True)


def shown(message: str) -> str:
    return str(escape(message))


def form(review_id, *choices):
    """Form data, one entry per proposal: 'accept', 'reject' or ('edit', amount)."""
    data = {"review_id": review_id}
    for index, choice in enumerate(choices):
        decision, amount = (choice, "") if isinstance(choice, str) else choice
        data[f"lines-{index}-decision"] = decision
        data[f"lines-{index}-amount"] = amount
    return data


def submit(client, data):
    return client.post(APPLY, query_string=QUERY, data=data)


# ---- switched off, signed out, CSRF ------------------------------------------------------------
def test_budgets_page_links_to_the_review_only_when_enabled(app, alice_client):
    assert URL not in text(alice_client.get("/budgets/", query_string=QUERY))
    app.config["ASSISTANT_ENABLED"] = True
    body = text(alice_client.get("/budgets/", query_string=QUERY))
    assert 'href="/budgets/review/?year=2026&amp;month=6"' in body
    assert ">Review with AI<" in body


@pytest.mark.parametrize("method, path", [("GET", URL), ("POST", START), ("POST", APPLY), ("POST", DISCARD)])
def test_every_page_is_404_when_switched_off(alice_client, method, path):
    assert alice_client.open(path, method=method, query_string=QUERY).status_code == 404


@pytest.mark.parametrize("is_enabled", [False, True])
@pytest.mark.parametrize("method, path", [("GET", URL), ("POST", START), ("POST", APPLY), ("POST", DISCARD)])
def test_every_page_requires_login(app, client, method, path, is_enabled):
    app.config["ASSISTANT_ENABLED"] = is_enabled
    response = client.open(path, method=method, query_string=QUERY)
    assert response.status_code == 302 and "/auth/login" in response.headers["Location"]


def _csrf_client(app):
    client = app.test_client()
    app.config["WTF_CSRF_ENABLED"] = False
    login(client, password=PASSWORD)
    app.config["WTF_CSRF_ENABLED"] = True
    return client


@pytest.mark.parametrize("path", [START, APPLY, DISCARD])
def test_posts_without_a_csrf_token_are_rejected(app, finances, enabled, path):
    client = _csrf_client(app)
    assert client.post(path, query_string=QUERY, data={"review_id": "x"}).status_code == 400
    assert budgets_of(finances[0]) == ALICE_BUDGETS_BEFORE


def _form_posting_to(body: str, path: str) -> str:
    """The HTML of the <form> whose action starts with `path`."""
    start = body.index(f'action="{path}')
    return body[body.rindex("<form", 0, start): body.index("</form>", start)]


def test_start_and_review_forms_carry_csrf_tokens(app, finances, script):
    alice, _ = finances
    client = _csrf_client(app)
    assert 'name="csrf_token"' in _form_posting_to(text(client.get(URL, query_string=QUERY)), START)
    script(proposes((cid(alice, "Groceries"), "280.00", "Reason.")))
    review_graph.start_review(alice.id, JUNE_2026)
    body = text(client.get(URL, query_string=QUERY))
    for path in (APPLY, DISCARD):
        assert 'name="csrf_token"' in _form_posting_to(body, path), path


# ---- the start page --------------------------------------------------------------------------
def test_start_page_explains_what_happens_and_what_is_shared(alice_client, enabled):
    response = page(alice_client)
    body = text(response)
    assert response.status_code == 200
    assert "Google Gemini" in body and "Nothing is saved until you approve" in body
    assert 'action="/budgets/review/start?year=2026&amp;month=6"' in body
    assert 'role="status"' in body and "js/assistant.js" in body
    assert BUDGETS_NAV_ACTIVE.search(body)
    assert response.headers["Cache-Control"] == "no-store"


def test_starting_shows_the_suggestions_on_the_review_page(alice_client, alice_review):
    body = text(page(alice_client))
    assert "Groceries" in body and "Dining Out" in body
    assert "$280.00" in body and "$40.00" in body and SECRET_REASON in body
    assert "$250.00" in body and "$120.00" in body  # budget, spent
    assert "3-month average: $300.00" in body
    assert f'value="{alice_review.review_id}"' in body


def test_the_average_shown_names_the_months_it_covers(bob_client, finances, script):
    """Bob has no records before June, so his average covers the minimum of 1 month."""
    _, bob = finances
    script(proposes((cid(bob, "Groceries"), "15.00", "Reason.")))
    bob_client.post(START, query_string=QUERY)
    body = text(page(bob_client))
    assert "1-month average: $0.00" in body and "3-month average" not in body


def test_review_page_is_accessible(alice_client, alice_review):
    body = text(page(alice_client))
    assert body.count("<fieldset") == 2 and body.count("<legend") == 2
    assert '<label class="form-check-label" for="lines-0-decision-0">' in body
    assert '<label class="form-label" for="lines-1-amount">' in body
    assert 'aria-describedby="lines-0-figures"' in body and 'id="lines-0-figures"' in body
    assert 'aria-describedby="lines-0-amount-hint"' in body
    assert 'role="status"' in body and "data-focus-on-load" in body
    assert BUDGETS_NAV_ACTIVE.search(body)


def test_names_and_reasons_are_escaped(alice_client, finances, script):
    alice, _ = finances
    evil = create_category(alice.id, "<b>Evil</b>", FlowType.EXPENSE)
    create_budget(alice.id, JUNE_2026, evil.id, D("10"))
    script(proposes((evil.id, "20.00", '<img src=x onerror=alert(1)>')))
    alice_client.post(START, query_string=QUERY)
    body = text(page(alice_client))
    assert "<b>Evil</b>" not in body and "&lt;b&gt;Evil&lt;/b&gt;" in body
    assert "<img src=x" not in body and "&lt;img src=x onerror=alert(1)&gt;" in body


# ---- approving -------------------------------------------------------------------------------
def test_accepting_saves_and_returns_to_budgets(alice_client, finances, alice_review):
    alice, _ = finances
    response = submit(alice_client, form(alice_review.review_id, "accept", "accept"))
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/budgets/?year=2026&month=6")
    assert budgets_of(alice) == {"Groceries": D("280.00"), "Dining Out": D("40.00"), "Transport": D("80.00")}
    body = text(alice_client.get(response.headers["Location"]))
    assert "Saved 2 budgets for June 2026 (1 new, 1 updated)." in body
    assert review_graph.pending_review(alice.id, JUNE_2026) is None


def test_editing_and_rejecting_through_the_form(alice_client, finances, alice_review):
    alice, _ = finances
    response = submit(alice_client, form(alice_review.review_id, ("edit", "199.99"), "reject"))
    assert response.status_code == 302
    assert budgets_of(alice) == {"Groceries": D("199.99"), "Transport": D("80.00")}


def test_an_amount_typed_without_choosing_edit_is_ignored(alice_client, finances, alice_review):
    alice, _ = finances
    submit(alice_client, form(alice_review.review_id, "accept", "reject") | {"lines-0-amount": "not a number"})
    assert budgets_of(alice)["Groceries"] == D("280.00")


def test_rejecting_everything_saves_nothing(alice_client, finances, alice_review):
    alice, bob = finances
    response = submit(alice_client, form(alice_review.review_id, "reject", "reject"))
    assert "No budgets were changed for June 2026." in text(alice_client.get(response.headers["Location"]))
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE and budgets_of(bob) == BOB_BUDGETS_BEFORE


@pytest.mark.parametrize("amount", ["", "abc", "0", "-5", "1.234", "1000000000000"])
def test_a_bad_edited_amount_is_shown_and_nothing_is_saved(alice_client, finances, alice_review, amount):
    alice, _ = finances
    response = submit(alice_client, form(alice_review.review_id, ("edit", amount), "accept"))
    body = text(response)
    assert response.status_code == 400
    assert 'aria-invalid="true"' in body and 'id="lines-0-amount-error"' in body
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE
    assert review_graph.pending_review(alice.id, JUNE_2026) == alice_review


def test_a_missing_decision_is_shown_and_nothing_is_saved(alice_client, finances, alice_review):
    alice, _ = finances
    data = form(alice_review.review_id, "accept", "accept")
    del data["lines-1-decision"]
    response = submit(alice_client, data)
    assert response.status_code == 400 and 'id="lines-1-decision-error"' in text(response)
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


def test_category_ids_from_the_form_are_ignored(alice_client, finances, alice_review):
    """Lines are matched to the server's own proposals; extra or forged fields do nothing."""
    alice, bob = finances
    data = form(alice_review.review_id, "accept", "reject") | {
        "lines-0-category_id": str(cid(bob, "Groceries")),
        "lines-5-decision": "accept",
        "category_id": str(cid(bob, "Groceries")),
    }
    assert submit(alice_client, data).status_code == 302
    assert budgets_of(alice) == {"Groceries": D("280.00"), "Transport": D("80.00")}
    assert budgets_of(bob) == BOB_BUDGETS_BEFORE


def test_a_stale_form_is_refused(alice_client, finances, alice_review):
    alice, _ = finances
    response = submit(alice_client, form("an-old-review", "accept", "accept"))
    assert response.status_code == 302 and response.headers["Location"].endswith(URL + "?year=2026&month=6")
    assert "changed while you were reviewing" in text(alice_client.get(response.headers["Location"]))
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE
    assert review_graph.pending_review(alice.id, JUNE_2026) == alice_review


def test_submitting_twice_applies_once(alice_client, finances, alice_review):
    alice, _ = finances
    data = form(alice_review.review_id, ("edit", "199.99"), "reject")
    submit(alice_client, data)
    response = submit(alice_client, form(alice_review.review_id, ("edit", "1.00"), "accept"))
    assert "There is no budget review waiting for approval for June 2026." in text(alice_client.get(response.headers["Location"]))
    assert budgets_of(alice) == {"Groceries": D("199.99"), "Transport": D("80.00")}


def test_discarding_saves_nothing(alice_client, finances, alice_review):
    alice, _ = finances
    response = alice_client.post(DISCARD, query_string=QUERY)
    assert response.status_code == 302
    assert "was discarded. Nothing was changed." in text(alice_client.get(response.headers["Location"]))
    assert review_graph.pending_review(alice.id, JUNE_2026) is None
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


# ---- isolation -------------------------------------------------------------------------------
def _comparable(response) -> tuple[int, str]:
    """Status and body, without the per-request CSRF token value."""
    return response.status_code, re.sub(r'name="csrf_token" value="[^"]*"', "", text(response))


def _bob_tries_to_apply(bob_client, review_id):
    response = submit(bob_client, form(review_id, "accept", "accept"))
    followed = bob_client.get(response.headers["Location"])  # shows (and clears) the flash message
    return response.status_code, response.headers["Location"], _comparable(followed)


def test_bob_never_sees_or_changes_alices_review(app, finances, bob_client, alice_client, script):
    alice, bob = finances
    page_before = _comparable(page(bob_client))
    apply_before = _bob_tries_to_apply(bob_client, "guess")

    script(proposes((cid(alice, "Groceries"), "280.00", SECRET_REASON)))
    alice_client.post(START, query_string=QUERY)
    pending = review_graph.pending_review(alice.id, JUNE_2026)
    assert pending is not None

    # Nothing Bob gets back depends on whether Alice has a review.
    assert _comparable(page(bob_client)) == page_before
    assert SECRET_REASON not in page_before[1] and "$280.00" not in page_before[1]
    assert _bob_tries_to_apply(bob_client, pending.review_id) == apply_before
    bob_client.post(DISCARD, query_string=QUERY)

    assert review_graph.pending_review(alice.id, JUNE_2026) == pending
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE and budgets_of(bob) == BOB_BUDGETS_BEFORE


# ---- cooldown, errors and logs -----------------------------------------------------------------
def test_starting_uses_the_assistants_cooldown(app, alice_client, finances, script):
    alice, _ = finances
    now = [1000.0]
    app.extensions[COOLDOWN_EXTENSION] = Cooldown(5, clock=lambda: now[0])
    app.extensions[COOLDOWN_EXTENSION].acquire(alice.id)  # e.g. a question asked on the assistant page
    model = script()
    now[0] += 2
    response = alice_client.post(START, query_string=QUERY)
    assert response.status_code == 429
    assert "Please wait 3 more seconds before starting another review." in text(response)
    assert model.calls == []


@pytest.mark.parametrize(
    "step, message, status",
    [
        (FakeAPIError(429, "quota exceeded for project 12345"), RATE_LIMIT_MESSAGE, 429),
        (TimeoutError("internal detail"), REVIEW_UNAVAILABLE_MESSAGE, 503),
        (reply("internal detail"), INVALID_OUTPUT_MESSAGE, 503),
    ],
)
def test_model_failures_are_friendly(alice_client, finances, script, step, message, status):
    script(step)
    response = alice_client.post(START, query_string=QUERY)
    body = text(response)
    assert response.status_code == status
    assert shown(message) in body
    assert "internal detail" not in body and "12345" not in body
    assert 'action="/budgets/review/start' in body  # the start button is there to try again


def test_nothing_to_review_is_explained(alice_client, script):
    response = alice_client.post(START, query_string=QUERY)
    assert response.status_code == 200 and shown(NOTHING_TO_REVIEW_MESSAGE) in text(response)


def test_broken_ai_install_is_friendly(alice_client, enabled, monkeypatch):
    monkeypatch.setitem(sys.modules, "app.ai.review.graph", None)  # importing it now fails
    response = page(alice_client)
    assert response.status_code == 503 and shown(REVIEW_UNAVAILABLE_MESSAGE) in text(response)
    for path in (APPLY, DISCARD):
        response = alice_client.post(path, query_string=QUERY, data={})
        assert response.headers["Location"].endswith("/budgets/?year=2026&month=6"), path
        assert shown(REVIEW_UNAVAILABLE_MESSAGE) in text(alice_client.get(response.headers["Location"])), path


def test_an_unexpected_failure_while_saving_is_friendly(alice_client, finances, alice_review, monkeypatch):
    from app.services import budget_service

    alice, _ = finances

    def broken(*_args, **_kwargs):
        raise RuntimeError("internal detail")

    monkeypatch.setattr(budget_service, "save_budget_amounts", broken)
    response = submit(alice_client, form(alice_review.review_id, "accept", "accept"))
    assert response.headers["Location"].endswith("/budgets/?year=2026&month=6")
    assert shown(REVIEW_UNAVAILABLE_MESSAGE) in text(alice_client.get(response.headers["Location"]))
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


def test_no_prompts_reasons_or_amounts_in_logs(alice_client, finances, script, caplog):
    caplog.set_level(logging.DEBUG)
    alice, bob = finances
    script(proposes(
        (cid(alice, "Groceries"), "280.00", SECRET_REASON),
        (cid(bob, "Groceries"), "50.00", "dropped-reason-marker"),
    ))
    alice_client.post(START, query_string=QUERY)
    pending = review_graph.pending_review(alice.id, JUNE_2026)
    submit(alice_client, form(pending.review_id, ("edit", "4321.09")))
    script(FakeAPIError(500, "secret-error-detail 300.00"))
    alice_client.post(START, query_string=QUERY)

    assert budgets_of(alice)["Groceries"] == D("4321.09")
    for secret in (SECRET_REASON, "dropped-reason-marker", "4321.09", "280.00", "300.00", "Groceries", "secret-error-detail"):
        assert secret not in caplog.text, secret
    assert "FakeAPIError" in caplog.text  # the failure itself is still visible to operators


# ---- what the user is told after saving --------------------------------------------------------
def test_lines_that_no_longer_pass_the_checks_are_reported(alice_client, finances, script):
    from app.services.category_service import delete_category

    alice, _ = finances
    pets = create_category(alice.id, "Pets", FlowType.EXPENSE)
    create_budget(alice.id, JUNE_2026, pets.id, D("30.00"))
    script(proposes((cid(alice, "Groceries"), "280.00", "Reason."), (pets.id, "35.00", "Reason.")))
    alice_client.post(START, query_string=QUERY)
    pending = review_graph.pending_review(alice.id, JUNE_2026)
    delete_category(alice.id, pets.id)  # deleted while the review was waiting

    response = submit(alice_client, form(pending.review_id, "accept", "accept"))
    body = text(alice_client.get(response.headers["Location"]))
    assert "Saved 1 budget for June 2026 (0 new, 1 updated)." in body
    assert "1 line was skipped because the category or amount is no longer valid." in body
    assert budgets_of(alice) == {"Groceries": D("280.00"), "Transport": D("80.00")}


def test_a_failed_save_is_friendly(alice_client, finances, alice_review, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    from app.extensions import db

    alice, _ = finances
    real_commit = db.session.commit

    def failing_commit():
        raise SQLAlchemyError("disk full")

    monkeypatch.setattr(db.session, "commit", failing_commit)
    response = submit(alice_client, form(alice_review.review_id, "accept", "accept"))
    monkeypatch.setattr(db.session, "commit", real_commit)
    assert response.status_code == 302 and response.headers["Location"].endswith("/budgets/?year=2026&month=6")
    assert "Something went wrong while saving your changes." in text(alice_client.get(response.headers["Location"]))
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


def test_an_invalid_month_falls_back_to_the_current_month(alice_client, enabled):
    response = alice_client.get(URL, query_string={"year": "abc", "month": "13"})
    assert response.status_code == 200 and "That month isn&#39;t valid" in text(response)


# ---- choosing, and forms that don't line up --------------------------------------------------
def test_no_choice_is_made_for_the_user(alice_client, alice_review):
    """Every line needs an explicit choice: nothing is accepted just by pressing Save."""
    body = text(alice_client.get(URL, query_string=QUERY))
    assert body.count('type="radio"') == 6 and not re.search(r"\bchecked\b", body)


def test_change_without_an_amount_says_what_to_enter(alice_client, finances, alice_review):
    alice, _ = finances
    for blank in ("", "   "):
        response = submit(alice_client, form(alice_review.review_id, ("edit", blank), "accept"))
        assert response.status_code == 400 and shown(EDIT_AMOUNT_MESSAGE) in text(response)
        assert "Not a valid decimal value" not in text(response)
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE


@pytest.mark.parametrize(
    "fields",
    [
        # lines-1 and lines-2 must not be read as the first and second suggestion
        {"lines-1-decision": "reject", "lines-1-amount": "", "lines-2-decision": "accept", "lines-2-amount": ""},
        # a whole line missing
        {"lines-0-decision": "accept", "lines-0-amount": ""},
        # "²" passes str.isdigit() but not int(), which made WTForms itself fail
        {"lines-0-decision": "accept", "lines-1-decision": "accept", "lines-²-decision": "accept"},
    ],
)
def test_lines_posted_under_other_numbers_are_refused(alice_client, finances, alice_review, fields):
    alice, _ = finances
    response = submit(alice_client, {"review_id": alice_review.review_id} | fields)
    assert response.status_code == 302 and response.headers["Location"].endswith(URL + "?year=2026&month=6")
    assert "changed while you were reviewing" in text(alice_client.get(response.headers["Location"]))
    assert budgets_of(alice) == ALICE_BUDGETS_BEFORE
    assert review_graph.pending_review(alice.id, JUNE_2026) == alice_review


def test_a_review_another_request_finished_meanwhile(alice_client, alice_review, monkeypatch):
    def finished_elsewhere(*_args, **_kwargs):
        raise ReviewNotFound

    monkeypatch.setattr(review_graph, "resume_review", finished_elsewhere)
    response = submit(alice_client, form(alice_review.review_id, "accept", "accept"))
    assert response.headers["Location"].endswith("/budgets/?year=2026&month=6")
    body = text(alice_client.get(response.headers["Location"]))
    assert "There is no budget review waiting for approval for June 2026." in body


def test_discarding_when_nothing_is_waiting_says_so(alice_client, enabled):
    response = alice_client.post(DISCARD, query_string=QUERY)
    body = text(alice_client.get(response.headers["Location"]))
    assert "There is no budget review waiting for approval for June 2026." in body
    assert "was discarded" not in body
