"""A short per-user wait between assistant questions, to protect the model quota and cost.

Kept in memory, per process. With several worker processes each keeps its own
record, so a user gets at most one question per process per window. That is
enough to stop accidental double-submits and casual hammering.
"""
import threading
import time
from collections.abc import Callable


class Cooldown:
    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.seconds = seconds
        self._clock = clock
        self._last_asked: dict[int, float] = {}
        self._lock = threading.Lock()

    @property
    def tracked_users(self) -> int:
        return len(self._last_asked)

    def acquire(self, user_id: int) -> float:
        """Record a question from `user_id` now and return 0.

        If they asked too recently, record nothing and return how many seconds
        they still have to wait (so refused attempts never extend the wait).
        """
        with self._lock:
            now = self._clock()
            # Forget everyone whose wait is over, so the record stays small.
            self._last_asked = {
                uid: asked for uid, asked in self._last_asked.items() if now - asked < self.seconds
            }
            last = self._last_asked.get(user_id)
            if last is not None:
                return self.seconds - (now - last)
            self._last_asked = {**self._last_asked, user_id: now}
            return 0.0
