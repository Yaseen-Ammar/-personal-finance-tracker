"""The yearly report as a Deep Agents agent (deepagents.create_deep_agent).

    report writer:  write_todos (plans), task (asks an analyst), and the in-memory
                    file tools ls / read_file / write_file / edit_file. It writes
                    the report to /report.md in the agent's own state.
    analysts:       trends-analyst, budget-analyst, accounts-analyst. Each is a
                    small create_agent with only its own read-only tools.

Choices that keep it safe and cheap:
* Files live only in the agent's state (StateBackend). There is no real disk,
  no shell (`execute`), no glob/grep and no code execution: the default
  FilesystemMiddleware and SubAgentMiddleware (which would add those tools and
  a general-purpose subagent) are replaced by ones with exactly these tools.
* The user id and year are fixed in the tools on the server (tools.py).
* One RunLimits object caps the model calls and time across ALL the agents
  (limits.py); a capped run ends gracefully and is shown as incomplete. The
  recursion limits are only a backstop, set so the call cap is always hit first.
* Tool calls run one at a time (max_concurrency=1), which also avoids bursts
  against the provider's per-minute limit.
* LangSmith tracing is on only when LANGSMITH_TRACING and LANGSMITH_API_KEY are
  both set; the assistant and the budget review never trace (see the README).

Imported only when a report is written, so the app runs without these packages.
"""
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

from deepagents import CompiledSubAgent, FilesystemMiddleware, SubAgentMiddleware, create_deep_agent
from deepagents.backends import StateBackend
from flask import Flask
from langchain.agents import create_agent
from langchain.agents.middleware import TodoListMiddleware
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from langsmith import tracing_context

from app.ai.errors import (
    REPORT_FEATURE,
    REPORT_RATE_LIMIT_MESSAGE,
    REPORT_TIMEOUT_MESSAGE,
    REPORT_TOO_MANY_STEPS_MESSAGE,
    REPORT_UNAVAILABLE_MESSAGE,
    AssistantError,
    from_exception,
)
from app.currency import currency_code

from .facts import YearFacts, facts_json
from .limits import RunLimits, RunLimitsMiddleware, StopReason
from .prompt import ANALYSTS, REPORT_PATH, analyst_prompt, writer_prompt
from .tools import ReportTools, ToolLog, build_tools

logger = logging.getLogger(__name__)

MAX_MODEL_CALLS = 20  # across the writer and all analysts; a normal report needs about 12
REPORT_TIME_LIMIT_SECONDS = 150  # no new model call starts after this
MODEL_TIMEOUT_SECONDS = 30
# One attempt per call at the SDK level: its own retries would ignore Google's
# retry delay. RunLimitsMiddleware retries rate limits with that delay instead.
MODEL_MAX_RETRIES = 1
# Backstops only. A model turn is a few graph steps (middleware, model, tools),
# so these leave room for every call MAX_MODEL_CALLS allows, in either agent.
WRITER_RECURSION_LIMIT = 400
ANALYST_RECURSION_LIMIT = 200
MAX_CONCURRENCY = 1  # tool calls one at a time
WRITER_FILE_TOOLS = ["ls", "read_file", "write_file", "edit_file"]
TRACE_TAG = "yearly-report"
_TRUTHY = {"1", "true", "yes", "on"}

STOP_MESSAGES = {
    StopReason.CALLS: (
        f"The AI reached its limit of {MAX_MODEL_CALLS} steps before it finished, "
        "so parts of this report may be missing."
    ),
    StopReason.TIME: (
        f"The AI ran out of time ({REPORT_TIME_LIMIT_SECONDS} seconds) before it finished, "
        "so parts of this report may be missing."
    ),
}


@dataclass(frozen=True)
class AgentOutcome:
    text: str  # /report.md, or the writer's last message when it saved no file
    from_file: bool
    stopped: StopReason | None  # set when a cap ended the run early
    tool_outputs: tuple[str, ...]  # every tool result, for checking amounts

    @property
    def stop_message(self) -> str | None:
        return STOP_MESSAGES[self.stopped] if self.stopped else None


def tracing_enabled() -> bool:
    """LangSmith tracing for the report: only when both of its settings are present."""
    tracing = os.environ.get("LANGSMITH_TRACING", "").strip().lower() in _TRUTHY
    has_key = bool(os.environ.get("LANGSMITH_API_KEY", "").strip())
    return tracing and has_key


def load_report_model(app: Flask) -> BaseChatModel:
    return init_chat_model(app.config["AI_MODEL"], timeout=MODEL_TIMEOUT_SECONDS, max_retries=MODEL_MAX_RETRIES)


def _analyst(model: BaseChatModel, analyst, tools, limits: RunLimits, prompt: str) -> CompiledSubAgent:
    runnable = create_agent(
        model, tools=list(tools), system_prompt=prompt, middleware=[RunLimitsMiddleware(limits)]
    ).with_config({"recursion_limit": ANALYST_RECURSION_LIMIT})
    return CompiledSubAgent(name=analyst.name, description=analyst.description, runnable=runnable)


def build_agent(model: BaseChatModel, tools: ReportTools, limits: RunLimits, year: int, today: date, currency: str):
    backend = StateBackend()  # files live in the agent's state only, never on disk
    analysts = [
        _analyst(model, analyst, getattr(tools, analyst.toolset), limits, analyst_prompt(analyst, year, today, currency))
        for analyst in ANALYSTS
    ]
    return create_deep_agent(
        model,
        tools=[],
        system_prompt=writer_prompt(year, today, currency),
        backend=backend,
        middleware=[
            TodoListMiddleware(),
            # Replace the defaults by name: no execute/glob/grep, no general-purpose subagent.
            FilesystemMiddleware(backend=backend, tools=WRITER_FILE_TOOLS),
            SubAgentMiddleware(backend=backend, subagents=analysts),
            RunLimitsMiddleware(limits),
        ],
    )


def _file_text(files: object) -> str | None:
    data = files.get(REPORT_PATH) if isinstance(files, Mapping) else None
    content = data.get("content") if isinstance(data, Mapping) else data
    if isinstance(content, list):  # older deepagents stored a list of lines
        content = "\n".join(str(line) for line in content)
    return content if isinstance(content, str) and content.strip() else None


def _report_text(result: Mapping) -> tuple[str, bool]:
    """(text, from_file): /report.md, else the writer's last plain reply, else ""."""
    text = _file_text(result.get("files"))
    if text is not None:
        return text, True
    for message in reversed(result.get("messages") or []):
        if isinstance(message, AIMessage) and not message.tool_calls and message.text.strip():
            return message.text, False
    return "", False


def write_report(app: Flask, user_id: int, year: int, facts: YearFacts) -> AgentOutcome:
    """Run the agents for `user_id`'s `year`. Raises AssistantError (safe to show)."""
    log = ToolLog()
    limits = RunLimits(MAX_MODEL_CALLS, REPORT_TIME_LIMIT_SECONDS)
    with app.app_context():
        currency = currency_code()
    try:
        agent = build_agent(load_report_model(app), build_tools(app, user_id, year, log), limits, year,
                            date.today(), currency)
        config = {"recursion_limit": WRITER_RECURSION_LIMIT, "max_concurrency": MAX_CONCURRENCY}
        with tracing_context(enabled=tracing_enabled(), tags=[TRACE_TAG], metadata={"report_year": year}):
            result = agent.invoke({"messages": [HumanMessage(facts_json(facts))]}, config=config)
    except GraphRecursionError:
        logger.warning("%s stopped at its recursion limit", REPORT_FEATURE)
        raise AssistantError(REPORT_TOO_MANY_STEPS_MESSAGE) from None
    except Exception as exc:  # model, provider or tool failure: friendly message, class logged
        raise from_exception(
            exc,
            unavailable=REPORT_UNAVAILABLE_MESSAGE,
            feature=REPORT_FEATURE,
            rate_limited=REPORT_RATE_LIMIT_MESSAGE,
            timed_out=REPORT_TIMEOUT_MESSAGE,
        ) from None
    if limits.stopped:
        logger.warning("%s stopped early (%s cap) after %d model calls", REPORT_FEATURE, limits.stopped.value,
                       limits.calls)
    text, from_file = _report_text(result)
    return AgentOutcome(text=text, from_file=from_file, stopped=limits.stopped, tool_outputs=log.outputs)
