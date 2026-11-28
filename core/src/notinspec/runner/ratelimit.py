"""Client-side request budget for free-tier models (SPEC §8)."""

import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime

from notinspec.runner.provider import QuotaExhausted


class RateLimiter:
    """Paces requests to `per_minute` and stops at `per_day` (the day is UTC).

    Providers count per account, not per key, so everything sharing an account must share one
    limiter. Groq also counts per model: one limiter per model there (`Limiters`).
    Every attempt counts, retries included. Thread-safe: callers in several threads wait in
    turn (the claim extractors run in parallel).
    """

    def __init__(
        self,
        per_minute: int = 20,
        per_day: int = 50,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.per_minute = per_minute
        self.per_day = per_day
        self._clock = clock
        self._sleep = sleep
        self._recent: deque[float] = deque()
        self._day = ""
        self._used_today = 0
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            self._acquire()

    def _acquire(self) -> None:
        while True:
            # the day is read again after every wait, so a wait across midnight counts the
            # request against the day it is sent on
            now = self._clock()
            day = datetime.fromtimestamp(now, UTC).date().isoformat()
            if day != self._day:
                self._day, self._used_today = day, 0
            if self._used_today >= self.per_day:
                raise QuotaExhausted(f"daily budget of {self.per_day} requests used ({day} UTC)")
            while self._recent and self._recent[0] <= now - 60:
                self._recent.popleft()
            if len(self._recent) < self.per_minute:
                break
            self._sleep(self._recent[0] + 60 - now)
        self._recent.append(now)
        self._used_today += 1


class Limiters:
    """Rate limiters keyed the way the provider counts: one per model (Groq) or one shared by
    every model (OpenRouter). Each is created on first use."""

    def __init__(self, new: Callable[[], RateLimiter], *, per_model: bool) -> None:
        self._new = new
        self._per_model = per_model
        self._limiters: dict[str, RateLimiter] = {}
        self._lock = threading.Lock()

    def for_model(self, model: str) -> RateLimiter:
        key = model if self._per_model else ""
        with self._lock:
            if key not in self._limiters:
                self._limiters[key] = self._new()
            return self._limiters[key]
