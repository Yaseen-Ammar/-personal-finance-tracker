"""Reading a provider's retry-after delay, and recognising timeouts (app/ai/errors.py)."""
from types import SimpleNamespace

import pytest

from app.ai.errors import (
    HTTP_TOO_MANY_REQUESTS,
    RATE_LIMIT_MESSAGE,
    REPORT_RATE_LIMIT_MESSAGE,
    REPORT_TIMEOUT_MESSAGE,
    REPORT_UNAVAILABLE_MESSAGE,
    UNAVAILABLE_MESSAGE,
    from_exception,
    is_timeout,
    retry_after_seconds,
)

from .fake_chat_model import FakeAPIError
from .fake_chat_model import google_rate_limit as google_429


class ModelRateLimitError(Exception):
    """Named like LangChain's provider-neutral class, which wraps the SDK error."""


def wrapped(inner: BaseException) -> ModelRateLimitError:
    try:
        raise ModelRateLimitError("Error calling model") from inner
    except ModelRateLimitError as exc:
        return exc


# ---- retry-after -------------------------------------------------------------------------------
@pytest.mark.parametrize(("delay", "seconds"), [("17s", 17.0), ("0.5s", 0.5), ("2.25s", 2.25)])
def test_reads_googles_retry_info(delay, seconds):
    assert retry_after_seconds(google_429(delay)) == seconds


def test_reads_it_through_langchains_wrapper():
    assert retry_after_seconds(wrapped(google_429("9s"))) == 9.0


def test_a_retry_after_header_in_seconds_wins():
    assert retry_after_seconds(google_429(None, header="4")) == 4.0


def test_reads_the_delay_from_the_message_when_nothing_else_has_it():
    error = FakeAPIError(429, "Quota exceeded. Please retry in 3.5s.")
    assert retry_after_seconds(error) == 3.5


@pytest.mark.parametrize("delay", ["soon", "-5s", "s", ""])
def test_unreadable_delays_are_ignored(delay):
    assert retry_after_seconds(google_429(delay)) is None


def test_no_delay_at_all():
    assert retry_after_seconds(google_429(None)) is None
    assert retry_after_seconds(ValueError("nothing here")) is None


def test_a_bad_details_shape_never_raises():
    error = FakeAPIError(429)
    error.details = {"error": {"details": "not a list"}}
    error.response = SimpleNamespace(headers=None)
    assert retry_after_seconds(error) is None


# ---- timeouts ----------------------------------------------------------------------------------
class ReadTimeout(Exception):
    """Named like httpx's timeout."""


class ModelTimeoutError(Exception):
    """Named like LangChain's provider-neutral timeout."""


@pytest.mark.parametrize(
    "error",
    [TimeoutError(), ReadTimeout(), ModelTimeoutError(), FakeAPIError(504), FakeAPIError(408)],
)
def test_timeouts_are_recognised(error):
    assert is_timeout(error)


@pytest.mark.parametrize("error", [ValueError(), FakeAPIError(500), FakeAPIError(429)])
def test_other_errors_are_not_timeouts(error):
    assert not is_timeout(error)


def test_a_wrapped_timeout_is_recognised():
    try:
        raise RuntimeError("wrapper") from ReadTimeout()
    except RuntimeError as exc:
        assert is_timeout(exc)


# ---- the report's friendly messages ------------------------------------------------------------
def test_report_messages_for_rate_limits_timeouts_and_the_rest():
    options = {
        "unavailable": REPORT_UNAVAILABLE_MESSAGE,
        "feature": "Yearly report",
        "rate_limited": REPORT_RATE_LIMIT_MESSAGE,
        "timed_out": REPORT_TIMEOUT_MESSAGE,
    }
    limited = from_exception(google_429(), **options)
    assert (limited.message, limited.status) == (REPORT_RATE_LIMIT_MESSAGE, HTTP_TOO_MANY_REQUESTS)
    assert from_exception(ReadTimeout(), **options).message == REPORT_TIMEOUT_MESSAGE
    assert from_exception(FakeAPIError(500), **options).message == REPORT_UNAVAILABLE_MESSAGE


def test_the_assistants_messages_are_unchanged():
    assert from_exception(google_429()).message == RATE_LIMIT_MESSAGE
    assert from_exception(ReadTimeout()).message == UNAVAILABLE_MESSAGE
