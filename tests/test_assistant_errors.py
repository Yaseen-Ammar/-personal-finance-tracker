"""Cooldown and error classification for the assistant. No AI packages needed."""
import pytest

from app.ai.cooldown import Cooldown
from app.ai.errors import (
    RATE_LIMIT_MESSAGE,
    UNAVAILABLE_MESSAGE,
    cooldown_message,
    from_exception,
    is_rate_limit,
)


# ---- cooldown ----------------------------------------------------------------------------------
@pytest.fixture
def now():
    return [100.0]


def test_cooldown_blocks_a_quick_second_question(now):
    cooldown = Cooldown(5, clock=lambda: now[0])
    assert cooldown.acquire(1) == 0
    now[0] += 1.5
    assert cooldown.acquire(1) == pytest.approx(3.5)


def test_cooldown_allows_a_question_once_the_wait_is_over(now):
    cooldown = Cooldown(5, clock=lambda: now[0])
    cooldown.acquire(1)
    now[0] += 5
    assert cooldown.acquire(1) == 0


def test_refused_attempts_do_not_extend_the_wait(now):
    cooldown = Cooldown(5, clock=lambda: now[0])
    cooldown.acquire(1)
    for _ in range(3):
        now[0] += 1
        cooldown.acquire(1)
    now[0] += 2  # 5 seconds after the first, accepted, question
    assert cooldown.acquire(1) == 0


def test_cooldown_is_per_user(now):
    cooldown = Cooldown(5, clock=lambda: now[0])
    assert cooldown.acquire(1) == 0
    assert cooldown.acquire(2) == 0


def test_zero_seconds_disables_the_cooldown(now):
    cooldown = Cooldown(0, clock=lambda: now[0])
    assert cooldown.acquire(1) == 0
    assert cooldown.acquire(1) == 0


def test_cooldown_forgets_users_whose_wait_is_over(now):
    cooldown = Cooldown(5, clock=lambda: now[0])
    for user_id in range(100):
        cooldown.acquire(user_id)
    now[0] += 10
    cooldown.acquire(999)
    assert cooldown.tracked_users == 1


@pytest.mark.parametrize(
    "wait, expected",
    [(5, "Please wait 5 more seconds before asking another question."),
     (2.1, "Please wait 3 more seconds before asking another question."),
     (0.2, "Please wait 1 more second before asking another question.")],
)
def test_cooldown_message(wait, expected):
    assert cooldown_message(wait) == expected


# ---- rate-limit detection ----------------------------------------------------------------------
class WithCode(Exception):
    def __init__(self, code=None, status_code=None, status=None):
        super().__init__("provider failure")
        self.code, self.status_code, self.status = code, status_code, status


class Response:
    status_code = 429


class WithResponse(Exception):
    response = Response()


@pytest.mark.parametrize(
    "error",
    [WithCode(code=429), WithCode(status_code=429), WithCode(status="RESOURCE_EXHAUSTED"),
     WithCode(code="429"), WithResponse()],
)
def test_rate_limit_errors_are_recognised(error):
    assert is_rate_limit(error)


def test_rate_limit_is_found_in_a_wrapped_error():
    try:
        try:
            raise WithCode(code=429)
        except WithCode as inner:
            raise RuntimeError("wrapper") from inner
    except RuntimeError as outer:
        assert is_rate_limit(outer)


@pytest.mark.parametrize("error", [WithCode(code=500), WithCode(code=403), RuntimeError("429 in text only")])
def test_other_errors_are_not_rate_limits(error):
    assert not is_rate_limit(error)


def test_real_google_rate_limit_error_is_recognised():
    errors = pytest.importorskip("google.genai.errors")
    error = errors.ClientError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})
    assert is_rate_limit(error)


def test_real_google_permission_error_is_not_a_rate_limit():
    errors = pytest.importorskip("google.genai.errors")
    error = errors.ClientError(403, {"error": {"code": 403, "message": "denied", "status": "PERMISSION_DENIED"}})
    assert not is_rate_limit(error)


# ---- wording for other AI features (the budget review) -----------------------------------------
def test_cooldown_message_can_name_the_action():
    assert cooldown_message(2, action="starting another review") == (
        "Please wait 2 more seconds before starting another review."
    )


def test_from_exception_uses_the_default_message_unless_given_one():
    assert from_exception(RuntimeError("secret detail")).message == UNAVAILABLE_MESSAGE
    custom = from_exception(RuntimeError("secret detail"), unavailable="Suggestions aren't available.")
    assert (custom.message, custom.status) == ("Suggestions aren't available.", 503)


def test_rate_limits_keep_their_own_message_with_a_custom_default():
    error = from_exception(WithCode(code=429), unavailable="Suggestions aren't available.")
    assert (error.message, error.status) == (RATE_LIMIT_MESSAGE, 429)


def test_failures_are_logged_under_the_features_name_without_details(caplog):
    import logging

    from .fake_chat_model import FakeAPIError

    with caplog.at_level(logging.DEBUG):
        from_exception(RuntimeError("secret detail"), feature="Budget review")
        from_exception(FakeAPIError(429, "secret quota"), feature="Budget review")
        from_exception(RuntimeError("secret detail"))
    assert "Budget review request failed" in caplog.text
    assert "Budget review was rate-limited" in caplog.text
    assert "Assistant request failed" in caplog.text  # the assistant's default is unchanged
    assert "secret" not in caplog.text
