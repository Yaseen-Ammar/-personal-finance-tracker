"""A scripted stand-in for a chat model: no API key and no network.

Each call to the model returns the next scripted step. A step is an AIMessage,
a function of the conversation so far that returns one, or an exception to raise.
"""
from itertools import count
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

_ids = count(1)


class ScriptedChatModel(BaseChatModel):
    steps: list[Any] = Field(default_factory=list)
    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    def bind_tools(self, tools, **kwargs):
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


class FakeAPIError(Exception):
    """Shaped like a provider error: carries an HTTP status `code`."""

    def __init__(self, code: int, message: str = "fake provider failure"):
        super().__init__(message)
        self.code = code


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
