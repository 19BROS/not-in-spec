"""Asks a model once per (run, model, prompt), with caching, pacing and retries."""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol

from notinspec.runner.provider import (
    ChatRequest,
    Completion,
    Provider,
    ProviderError,
    QuotaExhausted,
    RateLimited,
    RequestTimeout,
    TransientError,
)
from notinspec.runner.ratelimit import Limiters

type AttemptObserver = Callable[[Completion | ProviderError], None]


@dataclass(frozen=True)
class CacheKey:
    run_id: str
    model: str
    prompt_hash: str
    # who serves the model ("groq", …): the same model ID on another provider is another
    # answer. None: unknown, an earlier run's answer is never reused
    provider: str | None = None


class ResponseCache(Protocol):
    def get(self, key: CacheKey) -> Completion | None: ...
    def put(self, key: CacheKey, completion: Completion) -> None: ...


class MemoryCache:
    def __init__(self) -> None:
        self._items: dict[CacheKey, Completion] = {}

    def get(self, key: CacheKey) -> Completion | None:
        return self._items.get(key)

    def put(self, key: CacheKey, completion: Completion) -> None:
        self._items[key] = completion


class ModelClient:
    """One answer per task, model and mode in a run (FAQ §4).

    A resumed run reuses cached answers. The cache key includes the run ID: `MemoryCache` keeps
    one run's answers, `db.stores.DbResponseCache` also gives an earlier run's answer to the same
    request (SPEC §7). A hit sends nothing, logs nothing, takes no rate limit and costs nothing:
    its `cost_usd` is 0, so a caller that logs it does not count the price twice. Only failures
    that produced no answer are retried; a wrong or malformed answer is a result. A rate limit
    asking to wait longer than `max_wait` pauses the run instead of sleeping.
    """

    def __init__(
        self,
        provider: Provider,
        *,
        limits: Limiters | None = None,
        cache: ResponseCache | None = None,
        max_attempts: int = 5,
        backoff: float = 2.0,
        max_wait: float = 120.0,
        max_retry_after: float | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._provider = provider
        self._limits = limits
        self._cache = cache if cache is not None else MemoryCache()
        self._max_attempts = max_attempts
        self._backoff = backoff
        self._max_wait = max_wait
        self._max_retry_after = max_retry_after
        self._sleep = sleep
        self._clock = clock
        self._paused: dict[str, tuple[float, str]] = {}

    def ask(
        self,
        run_id: str,
        request: ChatRequest,
        *,
        on_attempt: AttemptObserver | None = None,
        provider: str | None = None,
    ) -> Completion:
        """`provider`: who serves the model, part of the cache key (`CacheKey.provider`)."""
        key = CacheKey(run_id, request.model, request.prompt_hash(), provider)
        if (cached := self._cache.get(key)) is not None:
            # the request that got this answer keeps its price; this hit sent nothing
            return replace(cached, cost_usd=0.0)
        if (paused := self._paused.get(request.model)) is not None:
            deadline, reason = paused
            remaining = deadline - self._clock()
            if remaining > 0:
                raise QuotaExhausted(reason, retry_after=remaining)
            self._paused.pop(request.model, None)
        limit = self._limits.for_model(request.model) if self._limits is not None else None
        timeouts = 0
        for attempt in range(1, self._max_attempts + 1):
            reservation = limit.acquire(request) if limit is not None else None
            try:
                completion = self._complete(request, on_attempt)
            except RateLimited as e:
                # Do not let an invalid provider hint block every run for this model.
                if (
                    self._max_retry_after is not None
                    and e.retry_after is not None
                    and not (
                        math.isfinite(e.retry_after) and 0 <= e.retry_after <= self._max_retry_after
                    )
                ):
                    raise
                wait = e.retry_after if e.retry_after is not None else self._delay(attempt)
                if wait > self._max_wait:
                    reason = f"rate limited for {wait:.0f}s: {e}"
                    self._paused[request.model] = self._clock() + wait, reason
                    raise QuotaExhausted(reason, retry_after=wait) from e
                if attempt == self._max_attempts:
                    self._paused[request.model] = self._clock() + wait, str(e)
                    raise
            except RequestTimeout:
                timeouts += 1
                if timeouts > 1 or attempt == self._max_attempts:
                    raise
                wait = self._delay(attempt)
            except TransientError:
                if attempt == self._max_attempts:
                    raise
                wait = self._delay(attempt)
            else:
                if limit is not None and reservation is not None:
                    limit.settle(reservation, completion)
                self._cache.put(key, completion)
                return completion
            self._sleep(wait)
        raise AssertionError("unreachable")

    def _complete(self, request: ChatRequest, on_attempt: AttemptObserver | None) -> Completion:
        try:
            completion = self._provider.complete(request)
        except ProviderError as error:
            if on_attempt is not None:
                on_attempt(error)
            raise
        if on_attempt is not None:
            on_attempt(completion)
        return completion

    def _delay(self, attempt: int) -> float:
        return float(self._backoff * 2 ** (attempt - 1))
