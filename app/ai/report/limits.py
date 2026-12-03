"""Caps shared by the report writer and every analyst, and waiting out rate limits.

One RunLimits object is shared by all the agents in a run, because LangChain's
own ModelCallLimitMiddleware counts per agent, and an analyst runs as a separate
agent with its own recursion limit. Before every model call, in any agent:

* if the run has used MAX_MODEL_CALLS calls, or its time budget, the agent ends
  at once (a graceful stop, so whatever the writer saved so far is kept and the
  report is shown as incomplete), and every agent after it ends too;
* a rate limit (HTTP 429) is waited out and the call retried, using the delay
  the provider asked for (Google sends it as RetryInfo), but only while the
  wait still fits in the run's time budget and at most MAX_RATE_LIMIT_RETRIES
  times per call. Otherwise the error is raised and the report fails with a
  friendly message.

Imported only when a report is written (it needs LangChain).
"""
import enum
import logging
import threading
import time

from langchain.agents.middleware import AgentMiddleware, hook_config

from app.ai.errors import is_rate_limit, retry_after_seconds

logger = logging.getLogger(__name__)

clock = time.monotonic  # module-level so tests can control time
sleep = time.sleep  # module-level so tests don't wait

MAX_RATE_LIMIT_RETRIES = 3
DEFAULT_RATE_LIMIT_WAIT_SECONDS = 10.0  # when the provider doesn't say how long
MIN_SECONDS_FOR_A_CALL = 5.0  # don't wait for a retry that would leave no time to make it


class StopReason(str, enum.Enum):
    CALLS = "calls"
    TIME = "time"


class RunLimits:
    """The model-call and time budget for one report, shared by all its agents."""

    def __init__(self, max_calls: int, seconds: float) -> None:
        self.max_calls = max_calls
        self.seconds = seconds
        self._deadline = clock() + seconds
        self._calls = 0
        self._stopped: StopReason | None = None
        self._lock = threading.Lock()

    @property
    def calls(self) -> int:
        return self._calls

    @property
    def stopped(self) -> StopReason | None:
        return self._stopped

    def seconds_left(self) -> float:
        return self._deadline - clock()

    def start_call(self) -> bool:
        """Count one model call and return True, or record why not and return False."""
        with self._lock:
            if self._stopped is None and clock() >= self._deadline:
                self._stopped = StopReason.TIME
            elif self._stopped is None and self._calls >= self.max_calls:
                self._stopped = StopReason.CALLS
            if self._stopped is not None:
                return False
            self._calls += 1
            return True


class RunLimitsMiddleware(AgentMiddleware):
    """Add to every agent in the run, each with the same RunLimits."""

    def __init__(self, limits: RunLimits) -> None:
        super().__init__()
        self._limits = limits

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime) -> dict | None:
        if self._limits.start_call():
            return None
        return {"jump_to": "end"}

    def wrap_model_call(self, request, handler):
        retries = 0
        while True:
            try:
                return handler(request)
            except Exception as exc:
                wait = self._wait_before_retry(exc, retries)
                if wait is None:
                    raise
                logger.info(
                    "Yearly report was rate-limited; waiting %.1fs before retry %d of %d",
                    wait, retries + 1, MAX_RATE_LIMIT_RETRIES,
                )
                sleep(wait)
                retries += 1

    def _wait_before_retry(self, exc: Exception, retries: int) -> float | None:
        """Seconds to wait before retrying, or None to give up and raise."""
        if not is_rate_limit(exc) or retries >= MAX_RATE_LIMIT_RETRIES:
            return None
        asked = retry_after_seconds(exc)
        wait = DEFAULT_RATE_LIMIT_WAIT_SECONDS if asked is None else asked
        if wait + MIN_SECONDS_FOR_A_CALL > self._limits.seconds_left():
            return None
        return wait
