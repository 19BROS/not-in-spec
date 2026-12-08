"""A cost cap per run for the paid models under test (SPEC §8): Luna and DeepSeek draw from the
team's key, like jev, which has its own cap (`notinspec.jev.Budget`)."""

import threading
from collections.abc import Iterable

from notinspec.runner.provider import ChatRequest, Completion, ModelUnavailable, Provider

EVALUATION_COST_CAP_ENV = "NOTINSPEC_EVALUATION_COST_CAP_USD"
# per run; a 40-item run with k = 3 costs ~0.10–0.20 $ per paid model (SPEC §8, 2026-12-08)
EVALUATION_COST_CAP_USD = 1.0


class CappedProvider:
    """Sends a request only while the run has spent less than `cap_usd` on its models under test.
    Past the cap, a model that has charged something in this run is refused with
    `ModelUnavailable` (the executor marks it `unavailable`, the run ends cleanly); a model that
    never charged (the free local ones) goes on. An answer without a price counts as free.
    Requests already in flight finish, so a run can end a few answers over its cap.

    `spent_usd` and `charged`: what earlier passes of the same run spent, and on which models.
    Thread-safe: the models answer in parallel.
    """

    def __init__(
        self,
        inner: Provider,
        cap_usd: float,
        *,
        spent_usd: float = 0.0,
        charged: Iterable[str] = (),
    ) -> None:
        if cap_usd <= 0:
            raise ValueError("the cost cap must be positive")
        self.inner = inner
        self.cap_usd = cap_usd
        self._spent = spent_usd
        self._charged = set(charged)
        self._lock = threading.Lock()

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return self._spent

    def complete(self, request: ChatRequest) -> Completion:
        with self._lock:
            if self._spent >= self.cap_usd and request.model in self._charged:
                raise ModelUnavailable(
                    f"cost cap of {self.cap_usd:g} $ for the models under test of this run "
                    f"reached ({self._spent:.4f} $ spent; {EVALUATION_COST_CAP_ENV} raises it)"
                )
        completion = self.inner.complete(request)
        if completion.cost_usd:
            with self._lock:
                self._spent += completion.cost_usd
                self._charged.add(request.model)
        return completion


def cost_cap(value: str | None) -> float:
    """`NOTINSPEC_EVALUATION_COST_CAP_USD`: dollars per run; empty means 1."""
    if value is None or not value.strip():
        return EVALUATION_COST_CAP_USD
    try:
        cap = float(value)
    except ValueError:
        cap = 0.0
    if not cap > 0 or cap == float("inf"):
        raise ValueError(f"{EVALUATION_COST_CAP_ENV} must be a positive number, got {value!r}")
    return cap
