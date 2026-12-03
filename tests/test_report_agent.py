"""The yearly report's deep agent, driven by scripted fake models (no key, no network)."""
import logging
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("deepagents")
pytest.importorskip("markdown_it")

from langchain_core.messages import HumanMessage, ToolMessage  # noqa: E402

from app.ai.errors import (  # noqa: E402
    HTTP_OK,
    HTTP_TOO_MANY_REQUESTS,
    REPORT_EMPTY_MESSAGE,
    REPORT_RATE_LIMIT_MESSAGE,
    REPORT_TIMEOUT_MESSAGE,
    REPORT_UNAVAILABLE_MESSAGE,
    AssistantError,
)
from app.ai.report import agent as report_agent  # noqa: E402
from app.ai.report import limits, runner  # noqa: E402
from app.ai.report.facts import build_facts, facts_json  # noqa: E402
from app.ai.report.limits import StopReason  # noqa: E402
from app.ai.report.render import render_markdown  # noqa: E402
from app.ai.report.tools import ToolLog, build_tools  # noqa: E402
from app.ai.report.verify import UNVERIFIED  # noqa: E402

from .fake_chat_model import (  # noqa: E402
    FakeAPIError,
    RoutedChatModel,
    ScriptedChatModel,
    calls_tool,
    calls_tools,
    echo_tool_results,
    google_rate_limit,
    reply,
)
from .report_data import (  # noqa: E402
    ALICE_ONLY_AMOUNTS,
    BOB_ONLY_AMOUNTS,
    YEAR,
    alices_data_in,
    amounts_in,
    bobs_data_in,
    build_alice,
    build_bob,
)

WRITER, TRENDS, BUDGETS, ACCOUNTS = "report writer", "trends-analyst", "budget-analyst", "accounts-analyst"
MAIN_TOOLS = ("edit_file", "ls", "read_file", "task", "write_file", "write_todos")
TRENDS_TOOLS = ("category_breakdown", "monthly_trend", "year_overview")
BUDGET_TOOLS = ("budgets_by_month",)
ACCOUNT_TOOLS = ("account_activity", "transfers_summary")

# $6,000.00 is in the facts table and $300.00 only in a tool result (January's
# spending); $123.45 is in neither, so it must be flagged.
BODY = (
    "## Executive summary\nYou earned $6,000.00 in 2026 and saved most of it.\n\n"
    "## Findings\n- January spending was $300.00.\n- A hidden cost of $123.45 appeared.\n\n"
    "## Suggestions\n1. Keep a monthly grocery budget.\n2. Review subscriptions.\n3. Keep saving."
)


@pytest.fixture
def finances(seeded_user, seeded_other):
    build_alice(seeded_user)
    build_bob(seeded_other)
    return seeded_user, seeded_other


class Clock:
    def __init__(self, now: float = 0.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(limits, "clock", fake)
    return fake


@pytest.fixture
def slept(monkeypatch, clock):
    """Waits are recorded and move the fake clock on, instead of sleeping."""
    waits = []

    def fake_sleep(seconds):
        waits.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(limits, "sleep", fake_sleep)
    return waits


def trends_script():
    return [
        calls_tools(("year_overview", {}), ("monthly_trend", {}), ("category_breakdown", {"kind": "expense"})),
        echo_tool_results,
    ]


def budget_script():
    return [calls_tool("budgets_by_month"), echo_tool_results]


def accounts_script():
    return [calls_tools(("account_activity", {}), ("transfers_summary", {})), echo_tool_results]


def delegate_to_everyone():
    return [
        calls_tool("write_todos", todos=[
            {"content": "Income and spending trends", "status": "in_progress"},
            {"content": "Budgets against actual spending", "status": "pending"},
            {"content": "Accounts and transfers", "status": "pending"},
            {"content": "Write /report.md", "status": "pending"},
        ]),
        calls_tool("task", description="Income and spending trends in 2026.", subagent_type=TRENDS),
        calls_tool("task", description="Budgets against actual spending in 2026.", subagent_type=BUDGETS),
        calls_tool("task", description="Accounts and transfers in 2026.", subagent_type=ACCOUNTS),
    ]


def writes(body: str = BODY, path: str = "/report.md"):
    return calls_tool("write_file", file_path=path, content=body)


@pytest.fixture
def script(app, monkeypatch, clock):
    """script(writer=[...], trends=[...], ...): every agent answers from its own script."""

    def _script(writer, trends=(), budget=(), accounts=()) -> RoutedChatModel:
        model = RoutedChatModel(routes={
            WRITER: ScriptedChatModel(steps=list(writer)),
            TRENDS: ScriptedChatModel(steps=list(trends)),
            BUDGETS: ScriptedChatModel(steps=list(budget)),
            ACCOUNTS: ScriptedChatModel(steps=list(accounts)),
        })
        monkeypatch.setattr(report_agent, "load_report_model", lambda _app: model)
        return model

    return _script


def happy(script, body: str = BODY) -> RoutedChatModel:
    return script(
        [*delegate_to_everyone(), writes(body), reply("The report is in /report.md.")],
        trends_script(), budget_script(), accounts_script(),
    )


def write(app, user, year: int = YEAR):
    return report_agent.write_report(app, user.id, year, build_facts(user.id, year))


def seen_text(model: RoutedChatModel) -> str:
    return "\n".join(str(message.content) for call in model.calls for message in call)


def calls_of(model: RoutedChatModel, role: str) -> int:
    return len(model.routes[role].calls)


# ---- the normal run ----------------------------------------------------------------------------
def test_the_report_is_planned_delegated_and_written_to_the_state_file(app, finances, script):
    alice, _ = finances
    model = happy(script)
    outcome = write(app, alice)
    assert outcome.text == BODY and outcome.from_file and outcome.stopped is None
    assert [calls_of(model, role) for role in (WRITER, TRENDS, BUDGETS, ACCOUNTS)] == [6, 2, 2, 2]


def test_the_report_writer_and_each_analyst_get_only_their_tools(app, finances, script):
    model = happy(script)
    write(app, finances[0])
    assert set(model.bindings) == {MAIN_TOOLS, TRENDS_TOOLS, BUDGET_TOOLS, ACCOUNT_TOOLS}


def test_only_the_three_analysts_can_be_asked(app, finances, script):
    def answer(messages):
        result = messages[-1]
        assert isinstance(result, ToolMessage)
        assert "does not exist" in result.text
        assert all(f"`{name}`" in result.text for name in (TRENDS, BUDGETS, ACCOUNTS))
        return writes()

    script([calls_tool("task", description="Anything.", subagent_type="general-purpose"), answer, reply("Done.")])
    assert write(app, finances[0]).from_file


def test_there_is_no_shell_or_code_execution(app, finances, script):
    def answer(messages):
        assert "not a valid tool" in messages[-1].text
        return writes()

    script([calls_tool("execute", command="echo hi"), answer, reply("Done.")])
    assert write(app, finances[0]).text == BODY


def test_files_stay_in_the_agents_state_and_never_reach_the_disk(app, finances, script):
    probe = f"ledgerly-probe-{uuid.uuid4().hex}.md"
    script([writes("probe", path=f"/{probe}"), writes(), reply("Done.")])
    outcome = write(app, finances[0])
    assert outcome.text == BODY
    assert not (Path.cwd() / probe).exists()
    assert not Path(Path.cwd().anchor, probe).exists()


def test_the_facts_are_given_to_the_report_writer_as_json(app, finances, script):
    alice, _ = finances
    model = happy(script)
    write(app, alice)
    first_call = model.routes[WRITER].calls[0]
    human = [message for message in first_call if isinstance(message, HumanMessage)]
    assert human[0].text == facts_json(build_facts(alice.id, YEAR))


def test_falls_back_to_the_final_message_when_no_file_is_written(app, finances, script):
    script([*delegate_to_everyone(), reply(BODY)], trends_script(), budget_script(), accounts_script())
    outcome = write(app, finances[0])
    assert outcome.text == BODY and not outcome.from_file and outcome.stopped is None


# ---- only the user's own data ------------------------------------------------------------------
def test_no_tool_takes_a_user_id(app, finances):
    tools = build_tools(app, finances[0].id, YEAR, ToolLog())
    for tool in (*tools.trends, *tools.budgets, *tools.accounts):
        assert set(tool.args) <= {"kind"}, tool.name


def _all_outputs(app, user) -> str:
    tools = build_tools(app, user.id, YEAR, ToolLog())
    outputs = []
    for tool in (*tools.trends, *tools.budgets, *tools.accounts):
        if tool.name == "category_breakdown":
            outputs += [tool.invoke({"kind": "expense"}), tool.invoke({"kind": "income"})]
        else:
            outputs.append(tool.invoke({}))
    return "\n".join(outputs)


def test_each_tool_returns_only_the_users_own_data(app, finances):
    alice, bob = finances
    alice_text, bob_text = _all_outputs(app, alice), _all_outputs(app, bob)
    # Between them, the tools return every amount each user has: the leak checks aren't empty.
    assert ALICE_ONLY_AMOUNTS <= amounts_in(alice_text)
    assert BOB_ONLY_AMOUNTS <= amounts_in(bob_text)
    assert "Checking" in alice_text and "BobBank" in bob_text
    assert bobs_data_in(alice_text) == []
    assert alices_data_in(bob_text) == []


def test_tools_record_what_they_returned(app, finances):
    log = ToolLog()
    tools = build_tools(app, finances[0].id, YEAR, log)
    first = tools.trends[0].invoke({})
    assert log.outputs == (first,)


def test_tools_work_from_a_background_thread(app, finances):
    tools = build_tools(app, finances[0].id, YEAR, ToolLog())
    result = {}
    thread = threading.Thread(target=lambda: result.setdefault("text", tools.accounts[1].invoke({})))
    thread.start()
    thread.join(10)
    assert "Checking" in result["text"] and "$750.00" in result["text"]


def test_the_model_only_ever_sees_the_current_users_data(app, finances, script):
    alice, _ = finances
    model = happy(script)
    write(app, alice)
    text = seen_text(model)
    assert {"6,000.00", "775.50", "5,224.50", "7,724.50"} <= amounts_in(text)
    assert "Checking" in text
    assert bobs_data_in(text) == []


def test_bobs_report_never_sees_alices_data(app, finances, script):
    _, bob = finances
    model = happy(script)
    write(app, bob)
    text = seen_text(model)
    assert {"4,242.42", "21.14", "4,221.28", "4,271.28"} <= amounts_in(text)
    assert "BobBank" in text
    assert alices_data_in(text) == []


# ---- caps ---------------------------------------------------------------------------------------
LOOP = 60  # more steps than any cap allows


def test_the_call_cap_stops_a_looping_report_writer(app, finances, script):
    todo = calls_tool("write_todos", todos=[{"content": "Think again", "status": "in_progress"}])
    model = script([todo] * LOOP)
    outcome = write(app, finances[0])
    assert outcome.stopped is StopReason.CALLS
    assert calls_of(model, WRITER) == report_agent.MAX_MODEL_CALLS


def test_the_call_cap_stops_a_looping_analyst(app, finances, script):
    model = script(
        [calls_tool("task", description="Trends.", subagent_type=TRENDS)] + [reply("unreachable")],
        trends=[calls_tool("year_overview")] * LOOP,
    )
    outcome = write(app, finances[0])
    assert outcome.stopped is StopReason.CALLS
    assert calls_of(model, WRITER) + calls_of(model, TRENDS) == report_agent.MAX_MODEL_CALLS
    assert calls_of(model, WRITER) == 1  # the writer never got another turn


def test_the_time_cap_stops_the_run(app, finances, script, clock):
    def slow(_messages):
        clock.now += report_agent.REPORT_TIME_LIMIT_SECONDS / 2 + 1
        return calls_tool("write_todos", todos=[{"content": "Slowly", "status": "in_progress"}])

    model = script([slow] * LOOP)
    outcome = write(app, finances[0])
    assert outcome.stopped is StopReason.TIME
    assert calls_of(model, WRITER) == 2


# ---- rate limits and other failures ------------------------------------------------------------
def test_a_rate_limit_waits_for_googles_retry_after_and_tries_again(app, finances, script, slept):
    model = script([google_rate_limit("7s"), writes(), reply("Done.")])
    outcome = write(app, finances[0])
    assert slept == [7.0] and outcome.text == BODY and outcome.stopped is None
    assert calls_of(model, WRITER) == 3


def test_a_rate_limit_inside_an_analyst_is_retried_too(app, finances, script, slept):
    script(
        [calls_tool("task", description="Trends.", subagent_type=TRENDS), writes(), reply("Done.")],
        trends=[google_rate_limit("2.5s"), *trends_script()],
    )
    assert write(app, finances[0]).text == BODY
    assert slept == [2.5]


def test_a_rate_limit_without_a_delay_waits_the_default(app, finances, script, slept):
    script([google_rate_limit(None), writes(), reply("Done.")])
    write(app, finances[0])
    assert slept == [limits.DEFAULT_RATE_LIMIT_WAIT_SECONDS]


def test_a_retry_after_past_the_time_cap_fails_with_a_friendly_message(app, finances, script, slept):
    script([google_rate_limit("500s")])
    with pytest.raises(AssistantError) as caught:
        write(app, finances[0])
    assert (caught.value.message, caught.value.status) == (REPORT_RATE_LIMIT_MESSAGE, HTTP_TOO_MANY_REQUESTS)
    assert slept == []


def test_rate_limit_retries_are_limited(app, finances, script, slept):
    script([google_rate_limit("1s")] * (limits.MAX_RATE_LIMIT_RETRIES + 1))
    with pytest.raises(AssistantError) as caught:
        write(app, finances[0])
    assert caught.value.message == REPORT_RATE_LIMIT_MESSAGE
    assert slept == [1.0] * limits.MAX_RATE_LIMIT_RETRIES


def test_a_timeout_is_friendly(app, finances, script):
    script([TimeoutError("read timed out")])
    with pytest.raises(AssistantError) as caught:
        write(app, finances[0])
    assert caught.value.message == REPORT_TIMEOUT_MESSAGE


def test_other_failures_are_friendly_and_logged_without_details(app, finances, script, caplog):
    script([FakeAPIError(500, "boom with $6,000.00 inside")])
    with caplog.at_level(logging.INFO), pytest.raises(AssistantError) as caught:
        write(app, finances[0])
    assert caught.value.message == REPORT_UNAVAILABLE_MESSAGE
    assert "6,000.00" not in caplog.text and "FakeAPIError" in caplog.text


# ---- LangSmith tracing -------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("tracing", "key", "expected"),
    [
        ("true", "lsv2-test", True),
        ("TRUE", "lsv2-test", True),
        ("1", "lsv2-test", True),
        ("true", "", False),
        ("true", "   ", False),
        ("false", "lsv2-test", False),
        ("", "lsv2-test", False),
        (None, None, False),
    ],
)
def test_tracing_needs_both_langsmith_settings(monkeypatch, tracing, key, expected):
    for name, value in (("LANGSMITH_TRACING", tracing), ("LANGSMITH_API_KEY", key)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert report_agent.tracing_enabled() is expected


@pytest.mark.parametrize("enabled", [True, False])
def test_the_run_is_traced_only_when_langsmith_is_configured(app, finances, script, monkeypatch, enabled):
    recorded = []

    @contextmanager
    def fake_tracing_context(**kwargs):
        recorded.append(kwargs)
        yield

    monkeypatch.setattr(report_agent, "tracing_enabled", lambda: enabled)
    monkeypatch.setattr(report_agent, "tracing_context", fake_tracing_context)
    happy(script)
    write(app, finances[0])
    assert [entry["enabled"] for entry in recorded] == [enabled]
    assert "yearly-report" in recorded[0]["tags"]


def test_without_langsmith_settings_nothing_is_traced(app, finances, script, monkeypatch):
    from langsmith.utils import tracing_is_enabled

    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    seen = []

    def answer(_messages):
        seen.append(tracing_is_enabled())
        return writes()

    script([answer, reply("Done.")])
    write(app, finances[0])
    assert seen == [False]


# ---- the finished report (runner.run_report) ---------------------------------------------------
def test_the_report_flags_amounts_not_in_the_facts_or_tool_results(app, finances, script):
    happy(script)
    report = runner.run_report(app, finances[0].id, YEAR)
    assert report.incomplete is None
    assert report.unverified == ("$123.45",)
    assert f"$123.45 {UNVERIFIED}" in report.body
    assert f"$6,000.00 {UNVERIFIED}" not in report.body  # from the facts table
    assert f"$300.00 {UNVERIFIED}" not in report.body  # from a tool result
    assert "| Income | $6,000.00 |" in report.markdown


def test_a_capped_run_is_marked_incomplete(app, finances, script):
    todo = calls_tool("write_todos", todos=[{"content": "Again", "status": "in_progress"}])
    script([todo] * LOOP)
    report = runner.run_report(app, finances[0].id, YEAR)
    assert report.incomplete is not None and str(report_agent.MAX_MODEL_CALLS) in report.incomplete
    assert report.markdown.startswith("# Yearly financial report: 2026 (incomplete)")
    assert "> **Report incomplete.**" in report.markdown
    assert "| Income | $6,000.00 |" in report.markdown  # the facts are still there


def test_a_capped_run_keeps_what_was_written_so_far(app, finances, script):
    todo = calls_tool("write_todos", todos=[{"content": "Polish", "status": "in_progress"}])
    script([writes(), *[todo] * LOOP])
    report = runner.run_report(app, finances[0].id, YEAR)
    assert report.incomplete is not None
    assert "You earned $6,000.00" in report.body


def test_a_time_capped_run_is_marked_incomplete(app, finances, script, clock):
    def slow(_messages):
        clock.now += report_agent.REPORT_TIME_LIMIT_SECONDS + 1
        return writes()

    script([slow, reply("unreachable")])
    report = runner.run_report(app, finances[0].id, YEAR)
    assert report.incomplete is not None and "time" in report.incomplete
    assert "You earned $6,000.00" in report.body


def test_the_fallback_text_is_cleaned_flagged_and_rendered_exactly_like_the_file(app, finances, script):
    text = BODY + "\n\n<script>alert(1)</script> and ‮spoof"
    script([writes(text), reply("Done.")])
    from_file = runner.run_report(app, finances[0].id, YEAR)
    script([reply(text)])
    fallback = runner.run_report(app, finances[0].id, YEAR)
    assert fallback.body == from_file.body and fallback.unverified == from_file.unverified
    assert str(render_markdown(fallback.body)) == str(render_markdown(from_file.body))
    assert "<script>" not in str(render_markdown(fallback.body))
    assert "‮" not in fallback.body


def test_nothing_to_report_never_calls_the_model(app, seeded_user, script):
    model = script([])
    with pytest.raises(AssistantError) as caught:
        runner.run_report(app, seeded_user.id, YEAR)
    assert caught.value.status == HTTP_OK and "2026" in caught.value.message
    assert model.calls == []


def test_a_run_that_writes_nothing_fails(app, finances, script):
    script([reply("")])
    with pytest.raises(AssistantError) as caught:
        runner.run_report(app, finances[0].id, YEAR)
    assert caught.value.message == REPORT_EMPTY_MESSAGE


def test_a_broken_ai_install_is_friendly(app, finances, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "app.ai.report.agent", None)
    with pytest.raises(AssistantError) as caught:
        runner.run_report(app, finances[0].id, YEAR)
    assert caught.value.message == REPORT_UNAVAILABLE_MESSAGE
