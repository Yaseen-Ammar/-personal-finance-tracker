"""The assistant chat page, driven end to end by a scripted fake model (no key, no network)."""
import logging
import sys
import threading
import time
from datetime import date

import pytest

pytest.importorskip("langchain")

from langchain_core.messages import HumanMessage, SystemMessage  # noqa: E402
from markupsafe import escape  # noqa: E402

from app.ai import COOLDOWN_EXTENSION, agent  # noqa: E402
from app.ai.cooldown import Cooldown  # noqa: E402
from app.ai.errors import (  # noqa: E402
    EMPTY_ANSWER_MESSAGE,
    RATE_LIMIT_MESSAGE,
    TIME_LIMIT_MESSAGE,
    TOO_MANY_STEPS_MESSAGE,
    UNAVAILABLE_MESSAGE,
)
from app.services import account_service, budget_service  # noqa: E402

from .assistant_data import ALICE_SECRETS, ALL_TOOL_CALLS, build_alice, build_bob  # noqa: E402
from .fake_chat_model import (  # noqa: E402
    FakeAPIError,
    ScriptedChatModel,
    calls_tool,
    calls_tools,
    echo_tool_results,
    reply,
)

URL = "/assistant/"


@pytest.fixture
def finances(seeded_user, seeded_other):
    build_alice(seeded_user)
    build_bob(seeded_other)
    return seeded_user, seeded_other


@pytest.fixture
def script(app, monkeypatch):
    """script(*steps): turn the assistant on and answer with a scripted fake model."""
    app.config["ASSISTANT_ENABLED"] = True

    def _script(*steps) -> ScriptedChatModel:
        model = ScriptedChatModel(steps=list(steps))
        monkeypatch.setattr(agent, "load_chat_model", lambda: model)
        return model

    return _script


@pytest.fixture
def clock(app):
    """A controllable clock for the per-user cooldown."""
    now = [1000.0]
    app.extensions[COOLDOWN_EXTENSION] = Cooldown(app.config["ASSISTANT_COOLDOWN_SECONDS"], clock=lambda: now[0])
    return now


@pytest.fixture
def no_cooldown(app):
    app.extensions[COOLDOWN_EXTENSION] = Cooldown(0)


def ask(client, question):
    return client.post(URL, data={"question": question})


def shown(message: str) -> str:
    """A message as it appears in the (autoescaped) page."""
    return str(escape(message))


# ---- answering ---------------------------------------------------------------------------------
def test_answers_from_the_signed_in_users_data(alice_client, finances, script):
    script(calls_tool("list_accounts"), echo_tool_results)
    response = ask(alice_client, "Which account has the highest balance?")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Checking (checking): $2,965.00" in body
    assert "Which account has the highest balance?" in body
    assert 'id="answer-title"' in body


def test_model_gets_todays_date_currency_and_the_question(alice_client, finances, script):
    model = script(reply("ok"))
    ask(alice_client, "Am I over budget anywhere this month?")
    system, *_, question = model.calls[0]
    assert isinstance(system, SystemMessage)
    assert date.today().isoformat() in system.content and "USD" in system.content
    assert isinstance(question, HumanMessage)
    assert question.content == "Am I over budget anywhere this month?"


def test_question_whitespace_is_normalised(alice_client, script):
    model = script(reply("ok"))
    ask(alice_client, "  How much\n\ton   groceries?  ")
    assert model.calls[0][-1].content == "How much on groceries?"


def test_form_is_cleared_after_an_answer(alice_client, script):
    script(reply("All good."))
    body = ask(alice_client, "Anything over budget?").get_data(as_text=True)
    textarea = body.split('<textarea', 1)[1].split('</textarea>', 1)[0]
    assert "Anything over budget?" not in textarea


def test_model_output_is_escaped(alice_client, script):
    script(reply('<script>alert("x")</script>'))
    body = ask(alice_client, "hi").get_data(as_text=True)
    assert '<script>alert("x")</script>' not in body
    assert "&lt;script&gt;" in body


# ---- isolation through the whole agent ---------------------------------------------------------
def test_bob_only_ever_sees_bobs_data_through_every_tool(bob_client, finances, script):
    script(calls_tools(*ALL_TOOL_CALLS), echo_tool_results)
    body = ask(bob_client, "Tell me everything").get_data(as_text=True)
    assert "BobBank" in body and "bob-only-snack" in body
    for secret in ALICE_SECRETS:
        assert secret not in body, secret


def test_the_model_cannot_choose_the_user(bob_client, finances, script):
    alice, _ = finances
    script(
        calls_tools(("find_transactions", {"user_id": alice.id}), ("list_accounts", {"user_id": alice.id})),
        echo_tool_results,
    )
    body = ask(bob_client, "Show Alice's transactions").get_data(as_text=True)
    assert "bob-only-snack" in body and "BobBank" in body
    assert "weekly shop" not in body and "$2,965.00" not in body


def test_parallel_tool_calls_run_one_at_a_time(alice_client, finances, script, monkeypatch):
    """Tools share the request's database session, which must never be used concurrently."""
    state = {"active": 0, "peak": 0}
    lock = threading.Lock()

    def tracked(fn):
        def wrapper(*args, **kwargs):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            try:
                time.sleep(0.05)
                return fn(*args, **kwargs)
            finally:
                with lock:
                    state["active"] -= 1

        return wrapper

    monkeypatch.setattr(account_service, "summarize_accounts", tracked(account_service.summarize_accounts))
    monkeypatch.setattr(budget_service, "summarize", tracked(budget_service.summarize))
    script(calls_tools(("list_accounts", {}), ("budget_status", {"month": "2026-06"})), echo_tool_results)

    body = ask(alice_client, "Accounts and budgets?").get_data(as_text=True)
    assert "Checking (checking): $2,965.00" in body
    assert "Budgets for June 2026" in body
    assert state["peak"] == 1


# ---- validation --------------------------------------------------------------------------------
def test_too_long_question_is_rejected_before_calling_the_model(alice_client, script):
    model = script()
    response = ask(alice_client, "x" * 501)
    assert response.status_code == 200
    assert "at most 500 characters" in response.get_data(as_text=True)
    assert model.calls == []


def test_question_at_the_limit_is_accepted(alice_client, script):
    script(reply("fine"))
    assert "fine" in ask(alice_client, "x" * 500).get_data(as_text=True)


@pytest.mark.parametrize("question", ["", "   \n\t "])
def test_blank_question_is_rejected(alice_client, script, question):
    model = script()
    body = ask(alice_client, question).get_data(as_text=True)
    assert "Please type a question." in body and 'aria-invalid="true"' in body
    assert model.calls == []


def test_control_characters_are_rejected(alice_client, script):
    model = script()
    body = ask(alice_client, "hello\x00there").get_data(as_text=True)
    assert "invalid characters" in body
    assert model.calls == []


def test_model_name_comes_from_config_with_a_timeout_and_few_retries(app, monkeypatch):
    seen = {}
    monkeypatch.setattr(agent, "init_chat_model", lambda model, **kwargs: seen.update(model=model, **kwargs) or "model")
    app.config["AI_MODEL"] = "fake-provider:fake-model"
    assert agent.load_chat_model() == "model"
    assert seen == {
        "model": "fake-provider:fake-model",
        "timeout": agent.MODEL_TIMEOUT_SECONDS,
        "max_retries": agent.MODEL_MAX_RETRIES,
    }


# ---- friendly errors ---------------------------------------------------------------------------
def test_broken_ai_install_is_friendly(app, alice_client, monkeypatch):
    app.config["ASSISTANT_ENABLED"] = True
    monkeypatch.setitem(sys.modules, "app.ai.agent", None)  # importing it now fails
    response = ask(alice_client, "hi")
    assert response.status_code == 503
    assert shown(UNAVAILABLE_MESSAGE) in response.get_data(as_text=True)


def test_rate_limit_from_the_provider_is_friendly(alice_client, script):
    script(FakeAPIError(429, "quota exceeded for project 12345"))
    response = ask(alice_client, "How much did I spend?")
    body = response.get_data(as_text=True)
    assert response.status_code == 429
    assert shown(RATE_LIMIT_MESSAGE) in body and "quota exceeded" not in body
    assert "How much did I spend?" in body  # kept in the box so it can be retried


@pytest.mark.parametrize("error", [FakeAPIError(500, "internal detail"), FakeAPIError(403, "API key invalid"),
                                   RuntimeError("internal detail"), TimeoutError("internal detail")])
def test_model_and_api_errors_are_friendly(alice_client, script, error):
    script(error)
    response = ask(alice_client, "How much did I spend?")
    body = response.get_data(as_text=True)
    assert response.status_code == 503
    assert shown(UNAVAILABLE_MESSAGE) in body
    assert "internal detail" not in body and "API key" not in body


def test_runaway_tool_loop_is_stopped(alice_client, finances, script):
    # A fresh message every turn, as a real model would send (reusing one object
    # would make LangGraph treat the repeats as edits of the same message).
    model = script(*[lambda _messages: calls_tool("list_accounts")] * 40)
    response = ask(alice_client, "Loop forever")
    assert response.status_code == 503
    assert shown(TOO_MANY_STEPS_MESSAGE) in response.get_data(as_text=True)
    assert len(model.calls) < 40


def test_slow_answer_is_stopped_at_the_time_limit(alice_client, finances, script, monkeypatch):
    """A question gets one overall time budget, so a slow provider can't hold the page for minutes."""
    now = [0.0]
    monkeypatch.setattr(agent, "clock", lambda: now[0])

    def slow_first_turn(_messages):
        now[0] += agent.ANSWER_TIME_LIMIT_SECONDS + 1
        return calls_tool("list_accounts")

    model = script(slow_first_turn, reply("too late"))
    response = ask(alice_client, "Slow one")
    assert response.status_code == 503
    assert shown(TIME_LIMIT_MESSAGE) in response.get_data(as_text=True)
    assert len(model.calls) == 1  # the second model call was never made


def test_failures_log_the_http_status_but_not_the_message(alice_client, script, caplog):
    script(FakeAPIError(403, "key AIza-not-real is invalid"))
    ask(alice_client, "hi")
    assert "status 403" in caplog.text
    assert "AIza" not in caplog.text


def test_empty_answer_is_friendly(alice_client, script):
    script(reply("   "))
    response = ask(alice_client, "hi")
    assert response.status_code == 503
    assert shown(EMPTY_ANSWER_MESSAGE) in response.get_data(as_text=True)


def test_no_prompts_or_financial_data_in_logs(app, alice_client, finances, script, no_cooldown, caplog):
    caplog.set_level(logging.DEBUG)
    script(calls_tool("list_accounts"), echo_tool_results)
    assert "$2,965.00" in ask(alice_client, "secret-question-marker balance?").get_data(as_text=True)
    script(FakeAPIError(500, "secret-error-detail $2,965.00"))
    ask(alice_client, "another secret-question-marker")

    assert "secret-question-marker" not in caplog.text
    assert "2,965" not in caplog.text and "secret-error-detail" not in caplog.text
    assert "FakeAPIError" in caplog.text  # the failure itself is still visible to operators


def test_tracing_is_off_even_when_langsmith_tracing_is_switched_on(alice_client, finances, script, monkeypatch):
    """Prompts and tool output must never be sent to LangSmith from this app."""
    langsmith = pytest.importorskip("langsmith")
    from langsmith.utils import tracing_is_enabled

    seen = []

    def record_then(fn):
        def wrapper(*args, **kwargs):
            seen.append(("tool", tracing_is_enabled()))  # runs in LangGraph's worker thread
            return fn(*args, **kwargs)

        return wrapper

    def answer(_messages):
        seen.append(("model", tracing_is_enabled()))
        return reply("done")

    monkeypatch.setattr(account_service, "summarize_accounts", record_then(account_service.summarize_accounts))
    script(calls_tool("list_accounts"), answer)
    langsmith.configure(enabled=True)  # as if LANGSMITH_TRACING=true were set
    try:
        assert tracing_is_enabled() is True
        assert ask(alice_client, "balances?").status_code == 200
    finally:
        langsmith.configure(enabled=None)
    assert seen == [("tool", False), ("model", False)]


# ---- per-user cooldown -------------------------------------------------------------------------
def test_second_question_within_cooldown_is_refused(alice_client, script, clock):
    model = script(reply("first answer"), reply("later answer"))
    assert "first answer" in ask(alice_client, "one").get_data(as_text=True)

    clock[0] += 2
    response = ask(alice_client, "two")
    assert response.status_code == 429
    assert "Please wait 3 more seconds before asking another question." in response.get_data(as_text=True)
    assert len(model.calls) == 1

    clock[0] += 3
    response = ask(alice_client, "three")
    assert response.status_code == 200 and "later answer" in response.get_data(as_text=True)


def test_cooldown_is_per_user(alice_client, bob_client, script, clock):
    script(reply("for alice"), reply("for bob"))
    assert "for alice" in ask(alice_client, "a").get_data(as_text=True)
    assert "for bob" in ask(bob_client, "b").get_data(as_text=True)


def test_failed_answer_still_starts_the_cooldown(alice_client, script, clock):
    script(FakeAPIError(500))
    assert ask(alice_client, "a").status_code == 503
    assert ask(alice_client, "b").status_code == 429


def test_rejected_question_does_not_start_the_cooldown(alice_client, script, clock):
    script(reply("answered"))
    ask(alice_client, "   ")
    response = ask(alice_client, "real question")
    assert response.status_code == 200 and "answered" in response.get_data(as_text=True)
