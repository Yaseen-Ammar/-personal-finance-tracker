"""User-facing errors for the AI features, and recognising a provider's rate-limit
error (with its retry-after delay) and timeouts.

No LangChain imports: the routes use this module even when the AI packages
are not installed.
"""
import logging
import math
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

logger = logging.getLogger(__name__)

HTTP_OK = 200
HTTP_BAD_REQUEST = 400
HTTP_TOO_MANY_REQUESTS = 429
HTTP_SERVICE_UNAVAILABLE = 503

RATE_LIMIT_MESSAGE = (
    "The assistant is getting too many requests right now. Please wait a minute and try again."
)
UNAVAILABLE_MESSAGE = "The assistant couldn't answer right now. Please try again in a moment."
TOO_MANY_STEPS_MESSAGE = (
    "That question needed too many steps to answer. Try asking something more specific."
)
EMPTY_ANSWER_MESSAGE = "The assistant didn't come up with an answer. Try rephrasing your question."
TIME_LIMIT_MESSAGE = "That question took too long to answer. Please try again, or ask something simpler."

# The monthly budget review (app/ai/review).
REVIEW_UNAVAILABLE_MESSAGE = "Budget suggestions aren't available right now. Please try again in a moment."
INVALID_OUTPUT_MESSAGE = "The AI's budget suggestions couldn't be read. Please try again."
NO_SUGGESTIONS_MESSAGE = (
    "The AI didn't suggest any budget changes that could be used, so nothing was changed."
)
NOTHING_TO_REVIEW_MESSAGE = (
    "There's nothing to review for this month yet. Add some expenses or budgets first."
)
REVIEW_COOLDOWN_ACTION = "starting another review"
REVIEW_FEATURE = "Budget review"  # how its failures are labelled in the logs

# The yearly report (app/ai/report).
REPORT_FEATURE = "Yearly report"
REPORT_COOLDOWN_ACTION = "starting another report"
REPORT_UNAVAILABLE_MESSAGE = (
    "The yearly report couldn't be written right now. Please try again in a few minutes."
)
REPORT_RATE_LIMIT_MESSAGE = (
    "The AI service is getting too many requests right now. "
    "Please wait a minute or two and start the report again."
)
REPORT_TIMEOUT_MESSAGE = "The AI took too long to respond. Please try again in a few minutes."
REPORT_EMPTY_MESSAGE = "The AI didn't write a report. Please try again."
REPORT_TOO_MANY_STEPS_MESSAGE = "The report needed too many steps to write. Please try again."
REPORT_BUSY_MESSAGE = (
    "Several reports are being written right now. Please try again in a few minutes."
)

_RATE_LIMIT_STATUSES = {"429", "RESOURCE_EXHAUSTED"}
# LangChain's provider-neutral class, plus names used by common SDKs.
_RATE_LIMIT_CLASS_NAMES = {"ModelRateLimitError", "RateLimitError", "ResourceExhausted", "TooManyRequests"}
# LangChain's provider-neutral class, Python's own, and names used by httpx and common SDKs.
_TIMEOUT_CLASS_NAMES = {
    "TimeoutError", "ModelTimeoutError", "TimeoutException", "ReadTimeout", "WriteTimeout",
    "ConnectTimeout", "PoolTimeout", "DeadlineExceeded", "APITimeoutError",
}
_TIMEOUT_STATUSES = {408, 504}
_RETRY_INFO_TYPE = "google.rpc.RetryInfo"
_SECONDS = re.compile(r"\A\d+(?:\.\d+)?\Z", re.ASCII)  # a Retry-After header: "17" or "17.5"
_RETRY_DELAY = re.compile(r"\A(\d+(?:\.\d+)?)s\Z", re.ASCII)  # Google's "17s" / "0.5s"
_RETRY_IN_MESSAGE = re.compile(r"retry in (\d+(?:\.\d+)?)\s*s\b", re.ASCII | re.IGNORECASE)


class AssistantError(Exception):
    """A failure whose message is safe to show to the user."""

    def __init__(self, message: str, status: int = HTTP_SERVICE_UNAVAILABLE) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class ReviewNotFound(Exception):
    """No budget review is waiting for approval for this user and month."""


class StaleReview(Exception):
    """The submitted decisions belong to a different (older) review."""


class InvalidDecisions(Exception):
    """The decisions didn't have the expected shape. The review is still waiting."""


def nothing_to_report_message(year: int) -> str:
    return (
        f"There's nothing to report for {year} yet: no transactions, budgets or transfers "
        "were recorded that year."
    )


def cooldown_message(wait_seconds: float, *, action: str = "asking another question") -> str:
    seconds = max(1, math.ceil(wait_seconds))
    unit = "second" if seconds == 1 else "seconds"
    return f"Please wait {seconds} more {unit} before {action}."


def _chain(exc: BaseException | None):
    """The exception and everything it was raised from (providers often wrap errors)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _is_rate_limit_status(value: object) -> bool:
    return value is not None and str(value).strip().upper() in _RATE_LIMIT_STATUSES


def is_rate_limit(exc: BaseException) -> bool:
    for error in _chain(exc):
        if any(cls.__name__ in _RATE_LIMIT_CLASS_NAMES for cls in type(error).__mro__):
            return True
        response = getattr(error, "response", None)
        statuses = (
            getattr(error, "code", None),
            getattr(error, "status_code", None),
            getattr(error, "status", None),
            getattr(response, "status_code", None),
        )
        if any(_is_rate_limit_status(status) for status in statuses):
            return True
    return False


def http_status(exc: BaseException) -> int | None:
    """The provider's numeric HTTP status, if any error in the chain carries one."""
    for error in _chain(exc):
        for value in (getattr(error, "code", None), getattr(error, "status_code", None)):
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    return None


def is_timeout(exc: BaseException) -> bool:
    """A request that took too long: a timeout class anywhere in the chain, or HTTP 408/504."""
    for error in _chain(exc):
        if any(cls.__name__ in _TIMEOUT_CLASS_NAMES for cls in type(error).__mro__):
            return True
        if http_status(error) in _TIMEOUT_STATUSES:
            return True
    return False


def retry_after_seconds(exc: BaseException) -> float | None:
    """How long the provider asked us to wait before retrying, if it said.

    Looks through the chain (LangChain wraps the SDK's error) at, in order: an
    HTTP Retry-After header, Google's RetryInfo ("retryDelay": "17s") in the error
    details, and "Please retry in 17.5s." in the message. Never raises.
    """
    for error in _chain(exc):
        for read in (_header_delay, _retry_info_delay, _message_delay):
            try:
                seconds = read(error)
            except (AttributeError, TypeError, ValueError, OverflowError):
                seconds = None
            if seconds is not None:
                return seconds
    return None


def _header_delay(error: BaseException) -> float | None:
    headers = getattr(getattr(error, "response", None), "headers", None)
    value = headers.get("retry-after") if headers else None
    if not value:
        return None
    text = str(value).strip()
    if _SECONDS.match(text):
        return float(text)
    when = parsedate_to_datetime(text)  # the other allowed form: an HTTP date
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _retry_info_delay(error: BaseException) -> float | None:
    details = getattr(error, "details", None)
    body = details.get("error") if isinstance(details, Mapping) else None
    items = body.get("details") if isinstance(body, Mapping) else None
    if not isinstance(items, list):
        return None
    for item in items:
        if isinstance(item, Mapping) and str(item.get("@type", "")).endswith(_RETRY_INFO_TYPE):
            match = _RETRY_DELAY.match(str(item.get("retryDelay", "")).strip())
            if match:
                return float(match.group(1))
    return None


def _message_delay(error: BaseException) -> float | None:
    match = _RETRY_IN_MESSAGE.search(str(error))
    return float(match.group(1)) if match else None


def from_exception(
    exc: BaseException,
    *,
    unavailable: str = UNAVAILABLE_MESSAGE,
    feature: str = "Assistant",
    rate_limited: str = RATE_LIMIT_MESSAGE,
    timed_out: str | None = None,
) -> AssistantError:
    """Log a failure and turn it into a friendly AssistantError.

    Only the exception's class and HTTP status are logged, never its message:
    provider errors can quote the prompt, and tool errors can contain financial
    data. The status is enough to tell a bad key (401/403) or a wrong AI_MODEL
    (404) from a provider outage (5xx). Each feature can word its own messages:
    `rate_limited` for a rate limit, `timed_out` for a timeout (when not given,
    timeouts get `unavailable`), and `unavailable` for everything else;
    `feature` names the feature in the log.
    """
    kind = f"{type(exc).__module__}.{type(exc).__qualname__}"
    status = http_status(exc) or "n/a"
    if is_rate_limit(exc):
        logger.warning("%s was rate-limited by the model provider (%s, status %s)", feature, kind, status)
        return AssistantError(rate_limited, HTTP_TOO_MANY_REQUESTS)
    if timed_out is not None and is_timeout(exc):
        logger.warning("%s timed out waiting for the model provider (%s, status %s)", feature, kind, status)
        return AssistantError(timed_out)
    logger.error("%s request failed (%s, status %s)", feature, kind, status)
    return AssistantError(unavailable)
