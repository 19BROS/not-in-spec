"""Client-side request and token budgets for free-tier models (SPEC §8)."""

import json
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock

from notinspec.chunking.tokens import approx_tokens
from notinspec.runner.provider import ChatRequest, Completion, ProviderError, QuotaExhausted


class TokenBudgetExceeded(ProviderError):
    """This prompt cannot fit into one minute, regardless of how long the run waits."""


@dataclass(frozen=True)
class TokenBudget:
    per_minute: int
    output_per_minute: int | None = None
    per_day: int | None = None

    def __post_init__(self) -> None:
        if any(
            n <= 0 for n in (self.per_minute, self.output_per_minute, self.per_day) if n is not None
        ):
            raise ValueError("token budgets must be positive")


def completion_tokens(completion: Completion) -> tuple[int | None, int | None]:
    usage = completion.raw.get("usage")
    if not isinstance(usage, dict):
        return None, None
    prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
    return (
        prompt
        if isinstance(prompt, int) and not isinstance(prompt, bool) and prompt >= 0
        else None,
        output
        if isinstance(output, int) and not isinstance(output, bool) and output >= 0
        else None,
    )


def _input_tokens(request: ChatRequest) -> int:
    # Chat framing and schemas also cost tokens. A byte-based estimate gives code/Unicode
    # more headroom than the word estimate; reported usage can reveal further differences.
    parts = [message.content for message in request.messages]
    if request.response_schema is not None:
        parts.append(json.dumps(request.response_schema, ensure_ascii=False))
    return 8 + sum(4 + max(approx_tokens(part), (len(part.encode()) + 2) // 3) for part in parts)


@dataclass
class Reservation:
    sent_at: float
    prompt: int
    output: int
    day: str
    counts_request: bool = True

    @property
    def total(self) -> int:
        return self.prompt + self.output


class RateLimiter:
    """Pace requests and, for configured models, reserve prompt and completion tokens.

    A successful attempt reconciles its reservation with reported usage. Failures and replies
    without usage keep their reservation. The request budget always counts every attempt.
    """

    def __init__(
        self,
        per_minute: int = 20,
        per_day: int = 50,
        *,
        tokens: TokenBudget | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if per_minute <= 0 or per_day <= 0:
            raise ValueError("request budgets must be positive")
        self.per_minute = per_minute
        self.per_day = per_day
        self._tokens = tokens
        self._clock = clock
        self._sleep = sleep
        self._lock = Lock()
        self._recent: deque[Reservation] = deque()
        self._day = ""
        self._used_today = 0
        self._tokens_today = 0

    def acquire(self, request: ChatRequest | None = None) -> Reservation:
        budget = self._tokens
        prompt = output = 0
        if budget is not None and request is not None:
            prompt = _input_tokens(request)
            output = request.max_tokens or budget.output_per_minute or 1024
            if prompt + output > budget.per_minute or (
                budget.output_per_minute is not None and output > budget.output_per_minute
            ):
                raise TokenBudgetExceeded(
                    f"estimated {prompt} input + {output} output tokens exceed the "
                    f"minute budget for {request.model} (total {budget.per_minute}, "
                    f"output {budget.output_per_minute or budget.per_minute})"
                )

        while True:
            with self._lock:
                now = self._clock()
                day = datetime.fromtimestamp(now, UTC).date().isoformat()
                if day != self._day:
                    self._day, self._used_today, self._tokens_today = day, 0, 0
                if self._used_today >= self.per_day:
                    raise QuotaExhausted(
                        f"daily budget of {self.per_day} requests used ({day} UTC)",
                        retry_after=86400 - now % 86400,
                    )
                if (
                    budget
                    and budget.per_day
                    and self._tokens_today + prompt + output > budget.per_day
                ):
                    raise QuotaExhausted(
                        f"daily budget of {budget.per_day} tokens used ({day} UTC)",
                        retry_after=86400 - now % 86400,
                    )
                while self._recent and self._recent[0].sent_at <= now - 60:
                    self._recent.popleft()
                if self._fits(prompt, output):
                    reservation = Reservation(now, prompt, output, day)
                    self._recent.append(reservation)
                    self._used_today += 1
                    self._tokens_today += reservation.total
                    return reservation
                wait = self._recent[0].sent_at + 60 - now
            self._sleep(wait)

    def _fits(self, prompt: int, output: int) -> bool:
        if sum(r.counts_request for r in self._recent) >= self.per_minute:
            return False
        budget = self._tokens
        if budget is None:
            return True
        return sum(r.total for r in self._recent) + prompt + output <= budget.per_minute and (
            budget.output_per_minute is None
            or sum(r.output for r in self._recent) + output <= budget.output_per_minute
        )

    def settle(self, reservation: Reservation, completion: Completion) -> None:
        if self._tokens is None:
            return
        prompt, output = completion_tokens(completion)
        with self._lock:
            total = reservation.total
            if prompt is not None:
                reservation.prompt = max(reservation.prompt, prompt)
            if output is not None:
                reservation.output = output
            if reservation.day == self._day:
                self._tokens_today += reservation.total - total
            if reservation.output:
                # A slow answer uses the output budget when it arrives, even if its input
                # has already left the rolling window.
                self._recent.append(
                    Reservation(
                        self._clock(), 0, reservation.output, reservation.day, counts_request=False
                    )
                )
                reservation.output = 0


class Limiters:
    """Rate limiters keyed the way the provider counts, each created on first use."""

    def __init__(
        self,
        new: Callable[[], RateLimiter],
        *,
        per_model: bool,
        model_limiters: Mapping[str, Callable[[], RateLimiter]] | None = None,
    ) -> None:
        self._new = new
        self._per_model = per_model
        self._model_limiters = dict(model_limiters or {})
        if self._model_limiters and not per_model:
            raise ValueError("model token budgets require per-model limiters")
        self._limiters: dict[str, RateLimiter] = {}
        self._lock = Lock()

    def for_model(self, model: str) -> RateLimiter:
        key = model if self._per_model else ""
        with self._lock:
            if key not in self._limiters:
                self._limiters[key] = self._model_limiters.get(key, self._new)()
            return self._limiters[key]
