"""User-facing errors for the AI features, and recognising a provider's rate-limit error.

No LangChain imports: the routes use this module even when the AI packages
are not installed.
"""
import logging
import math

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

_RATE_LIMIT_STATUSES = {"429", "RESOURCE_EXHAUSTED"}
# LangChain's provider-neutral class, plus names used by common SDKs.
_RATE_LIMIT_CLASS_NAMES = {"ModelRateLimitError", "RateLimitError", "ResourceExhausted", "TooManyRequests"}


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


def from_exception(
    exc: BaseException, *, unavailable: str = UNAVAILABLE_MESSAGE, feature: str = "Assistant"
) -> AssistantError:
    """Log a failure and turn it into a friendly AssistantError.

    Only the exception's class and HTTP status are logged, never its message:
    provider errors can quote the prompt, and tool errors can contain financial
    data. The status is enough to tell a bad key (401/403) or a wrong AI_MODEL
    (404) from a provider outage (5xx). `unavailable` is the message for
    everything except a rate limit (timeouts included), so each feature can word
    it; `feature` names the feature in the log.
    """
    kind = f"{type(exc).__module__}.{type(exc).__qualname__}"
    status = http_status(exc) or "n/a"
    if is_rate_limit(exc):
        logger.warning("%s was rate-limited by the model provider (%s, status %s)", feature, kind, status)
        return AssistantError(RATE_LIMIT_MESSAGE, HTTP_TOO_MANY_REQUESTS)
    logger.error("%s request failed (%s, status %s)", feature, kind, status)
    return AssistantError(unavailable)
