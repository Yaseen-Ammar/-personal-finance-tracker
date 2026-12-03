"""A scripted stand-in for a chat model: no API key and no network.

Each call to the model returns the next scripted step. A step is an AIMessage,
a function of the conversation so far that returns one, or an exception to raise.
"""
from itertools import count
from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

_ids = count(1)


def _tool_name(tool) -> str:
    """The name of anything bind_tools accepts: a tool, a dict, a Pydantic class (as
    with_structured_output passes) or a function. Recording must never break binding."""
    if isinstance(tool, BaseTool):
        return tool.name
    if isinstance(tool, dict) and isinstance(tool.get("name"), str):
        return tool["name"]
    try:
        return convert_to_openai_tool(tool)["function"]["name"]
    except (TypeError, ValueError, KeyError, AttributeError):
        return getattr(tool, "__name__", type(tool).__name__)


class ScriptedChatModel(BaseChatModel):
    steps: list[Any] = Field(default_factory=list)
    calls: list[list[BaseMessage]] = Field(default_factory=list)
    # The tool names offered each time an agent bound tools, for checking who gets what.
    bindings: list[tuple[str, ...]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    def bind_tools(self, tools, **kwargs):
        self.bindings.append(tuple(sorted(_tool_name(tool) for tool in tools)))
        return self  # the script, not the model, decides which tools to call

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls.append(list(messages))
        if len(self.calls) > len(self.steps):
            raise AssertionError("The fake model was called more times than scripted.")
        step = self.steps[len(self.calls) - 1]
        if isinstance(step, BaseException):
            raise step
        message = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=message)])


class RoutedChatModel(ScriptedChatModel):
    """One fake model shared by several agents (as the real model is): each call goes
    to the script of the agent whose system prompt starts with "You are the <role>"."""

    routes: dict[str, ScriptedChatModel] = Field(default_factory=dict)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls.append(list(messages))
        system = next((m.text for m in messages if isinstance(m, SystemMessage)), "")
        for role, model in self.routes.items():
            if system.startswith(f"You are the {role} "):
                return model._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        raise AssertionError(f"No script for an agent whose prompt starts: {system[:60]!r}")


class FakeAPIError(Exception):
    """Shaped like a provider error: carries an HTTP status `code`."""

    def __init__(self, code: int, message: str = "fake provider failure"):
        super().__init__(message)
        self.code = code


def google_rate_limit(delay: str | None = "17s", header: str | None = None) -> FakeAPIError:
    """Shaped like google.genai's ClientError for a 429: the response JSON (with
    Google's RetryInfo when `delay` is given) and an HTTP response with headers."""
    error = FakeAPIError(429, "RESOURCE_EXHAUSTED")
    details = [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": []}]
    if delay is not None:
        details.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay})
    error.details = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": details}}
    error.response = SimpleNamespace(headers={"retry-after": header} if header else {})
    return error


def tool_call(name: str, args: dict | None = None) -> dict:
    return {"name": name, "args": args or {}, "id": f"call-{next(_ids)}", "type": "tool_call"}


def calls_tools(*calls: tuple[str, dict]) -> AIMessage:
    """One model turn that asks for several tools at once (parallel tool calls)."""
    return AIMessage(content="", tool_calls=[tool_call(name, args) for name, args in calls])


def calls_tool(name: str, **args) -> AIMessage:
    return calls_tools((name, args))


def reply(text: str) -> AIMessage:
    return AIMessage(content=text)


def echo_tool_results(messages: list[BaseMessage]) -> AIMessage:
    """Answer with exactly what the tools returned, so tests can see the tool output."""
    return reply("\n".join(str(m.content) for m in messages if isinstance(m, ToolMessage)))
