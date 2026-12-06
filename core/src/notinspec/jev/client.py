"""jev on the FIIT LiteLLM proxy (SPEC §8): `POST /v1/systemone`, a state and typed questions.

jev (`jev-openrouter`, answered as `typesafe/jev-…`) is a decision model: it answers each
question about a state with a probability (`choice`: one per option; `noul`: yes/no). Every
question of a request is answered on its own. It is a paid model on the team's shared key, so:

- the client asks only the models of `JevConfig.allowed_models` (`jev-openrouter`); the chat
  client's `FIIT.allowed_models` stays the two free models;
- it reads what each answer cost from `x-litellm-response-cost` and stops a run at its cap
  (`Budget`; `NOTINSPEC_JEV_COST_CAP_USD`, default 1 $), checked before every request. An
  answer that says no cost is charged a fixed estimate (`JevConfig.unknown_cost_usd`), so the
  cap still stops a run when the proxy stops reporting costs.

408, 429, 5xx and transport errors are retried with backoff. A request that fails for good
raises `JevError`: the stage stops with an error; a decision is never read as "neutral" or
"drop" because jev did not answer. An answer the caller cannot read is not retried either.
Every attempt, failed ones too, goes to `on_attempt` once its answer is checked, which the
caller appends to the call log (SPEC §10): an unusable answer is logged with its reason.
"""

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import httpx2

from notinspec.runner.openai_compat import FIIT

log = logging.getLogger(__name__)

JEV_MODEL = "jev-openrouter"
COST_CAP_ENV = "NOTINSPEC_JEV_COST_CAP_USD"
# LiteLLM's Timeout, rate limit, server and gateway errors (Cloudflare's 52x included)
_RETRY_STATUS = frozenset({408, 429, 500, 502, 503, 504, 520, 522, 524, 529})


@dataclass(frozen=True)
class JevConfig:
    base_url: str = FIIT.base_url
    api_key_env: str = FIIT.api_key_env
    model: str = JEV_MODEL
    # its own allowlist: a paid model on the team's key, allowed for this endpoint only
    # (team decision of 2026-12-03, docs/JEV_MIGRATION.md)
    allowed_models: frozenset[str] = frozenset({JEV_MODEL})
    # seconds per request: a median request took 0.3-0.8 s (experiments/nli runs 013-016), so
    # a proxy that takes the connection and never answers fails a stage after at most
    # 6 x 30 s + backoff (1+2+4+8+16 s), about 3.5 minutes, instead of 12.5 at 120 s
    timeout: float = 30.0
    attempts: int = 6
    max_backoff: float = 30.0
    workers: int = 8  # requests in flight per stage: ~18 pairs/s (experiments/nli run 013)
    cost_cap_usd: float = 1.0  # per run; a demo run costs well under 0.10 $
    # charged when a 200 answer says no cost (no `x-litellm-response-cost`, no `usage.cost`):
    # above every single request of runs 013-016 (median 1.6e-05 $ for V0, 3.6-3.8e-05 $ for
    # the `stated` and 015 forms, max 7.7e-05 $), so the cap errs on stopping early
    unknown_cost_usd: float = 0.0001


JEV = JevConfig()


class JevError(RuntimeError):
    """No answer was obtained, or the answer is not one the caller can use. Never a decision."""


class CostCapReached(JevError):
    """The run has spent its jev budget; nothing more is sent."""


class Budget:
    """What one run has spent on jev. Shared by every stage of the run, thread-safe."""

    def __init__(self, cap_usd: float) -> None:
        if cap_usd <= 0:
            raise ValueError("the jev cost cap must be positive")
        self.cap_usd = cap_usd
        self._spent = 0.0
        self._lock = threading.Lock()

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return self._spent

    def check(self) -> None:
        """Raises CostCapReached once the cap is reached. Requests already in flight finish,
        so a run can end a few requests (a few hundredths of a cent) over its cap."""
        with self._lock:
            if self._spent >= self.cap_usd:
                raise CostCapReached(
                    f"jev cost cap of {self.cap_usd:g} $ for this run reached "
                    f"({self._spent:.4f} $ spent; {COST_CAP_ENV} raises it)"
                )

    def charge(self, cost_usd: float) -> None:
        with self._lock:
            self._spent += cost_usd


@dataclass(frozen=True)
class JevAttempt:
    """One request as sent and what came back, for the call log (append-only, SPEC §10)."""

    request: dict[str, Any]  # the whole body
    prompt_hash: str  # sha256 of the canonical body
    response: dict[str, Any] | None  # the raw body; None when no JSON answer came back
    error: str | None  # why this attempt has no usable answer
    cost_usd: float | None
    time: str  # UTC, ISO 8601, when the answer (or the error) arrived


@dataclass(frozen=True)
class JevAnswer:
    answers: dict[str, dict[str, Any]]  # per question name, as jev gave it
    model: str  # the model that answered, e.g. `typesafe/jev-1.14-20261014`
    cost_usd: float  # charged to the budget: the reported cost, else the estimate
    raw: dict[str, Any]
    prompt_hash: str | None = None  # the request's (`JevAttempt.prompt_hash`), as in the call log


def request_body(model: str, state: object, questions: Mapping[str, Any]) -> dict[str, Any]:
    return {"model": model, "state": state, "questions": dict(questions)}


def prompt_hash(body: Mapping[str, Any]) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class JevClient:
    """One per process: an HTTP client and the config. A run's budget comes with each request."""

    def __init__(
        self,
        api_key: str,
        config: JevConfig = JEV,
        *,
        transport: httpx2.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self._sleep = sleep
        self._http = httpx2.Client(
            base_url=config.base_url,
            timeout=config.timeout,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    @classmethod
    def from_env(
        cls, config: JevConfig = JEV, environ: Mapping[str, str] | None = None
    ) -> "JevClient":
        api_key = (environ if environ is not None else os.environ).get(config.api_key_env, "")
        if not api_key.strip():
            raise JevError(f"jev needs {config.api_key_env} (the FIIT LiteLLM proxy's key)")
        return cls(api_key.strip(), config)

    def ask(
        self,
        state: object,
        questions: Mapping[str, Any],
        *,
        budget: Budget,
        on_attempt: Callable[[JevAttempt], None],
        model: str | None = None,
        check: Callable[[JevAnswer], object] | None = None,
    ) -> JevAnswer:
        """Asks `questions` about `state`; every question must come back answered. `check`
        raises `JevError` when the caller cannot read an answer (e.g. a `choice` without numeric
        probabilities): that attempt is logged with the reason and the error is raised, without
        a retry."""
        model = model or self.config.model
        if model not in self.config.allowed_models:
            raise JevError(
                f"jev: model {model!r} is not allowed; allowed: "
                f"{', '.join(sorted(self.config.allowed_models))} (paid models share the "
                "team's budget, SPEC §8)"
            )
        body = request_body(model, state, questions)
        digest = prompt_hash(body)
        error: str | None = "not sent"
        for attempt in range(self.config.attempts):
            budget.check()
            raw, cost, error, wait = self._post(body)
            charged = cost
            if error is None and cost is None:
                charged = self.config.unknown_cost_usd
                log.warning(
                    "jev answered without a cost; %g $ charged to the run's budget instead",
                    charged,
                )
            if charged:
                budget.charge(charged)
            answer: JevAnswer | None = None
            unusable: JevError | None = None
            if error is None and raw is not None:
                try:
                    answer = replace(_answer(raw, questions, charged or 0.0), prompt_hash=digest)
                    if check is not None:
                        check(answer)
                except JevError as e:
                    unusable, error = e, f"unusable answer: {e}"
            # the call log gets what was sent, what came back, and why it cannot be used
            on_attempt(JevAttempt(body, digest, raw, error, cost, datetime.now(UTC).isoformat()))
            if unusable is not None:
                raise unusable
            if answer is not None:
                return answer
            if wait is None or attempt + 1 == self.config.attempts:
                break
            self._sleep(min(wait if wait > 0 else 2.0**attempt, self.config.max_backoff))
        raise JevError(f"jev gave no answer after {attempt + 1} attempt(s): {error}")

    def _post(
        self, body: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, float | None, str | None, float | None]:
        """(raw body, cost, error, wait): `wait` None = do not retry, 0 = retry with backoff."""
        try:
            response = self._http.post("/systemone", json=body)
        except httpx2.TransportError as e:  # timeouts included
            return None, None, f"{type(e).__name__}: {e}", 0.0
        status = response.status_code
        try:
            raw = response.json()
        except ValueError:
            raw = None
        raw = raw if isinstance(raw, dict) else None
        cost = _cost(response.headers, raw)
        if status == 200 and raw is not None and "error" not in raw:
            return raw, cost, None, None
        detail = f"HTTP {status}: {_message(raw) or response.text[:300]}"
        if status in _RETRY_STATUS:
            return raw, cost, detail, _retry_after(response.headers) if status == 429 else 0.0
        return raw, cost, detail, None


def _answer(raw: dict[str, Any], questions: Mapping[str, Any], cost: float) -> JevAnswer:
    answers = raw.get("answers")
    model = raw.get("model")
    if not isinstance(answers, dict) or not isinstance(model, str):
        raise JevError("jev's answer has no `answers` object or no `model`")
    missing = [name for name in questions if not isinstance(answers.get(name), dict)]
    if missing:
        raise JevError(f"jev did not answer {', '.join(missing)}")
    return JevAnswer({name: answers[name] for name in questions}, model, cost, raw)


def _cost(headers: Mapping[str, str], raw: dict[str, Any] | None) -> float | None:
    """`x-litellm-response-cost`, else the body's `usage.cost`; None when neither says."""
    for value in (headers.get("x-litellm-response-cost"), _usage_cost(raw)):
        if value is None:
            continue
        try:
            return float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    return None


def _usage_cost(raw: dict[str, Any] | None) -> object:
    usage = raw.get("usage") if raw else None
    return usage.get("cost") if isinstance(usage, dict) else None


def _message(raw: dict[str, Any] | None) -> str | None:
    error = raw.get("error") if raw else None
    if isinstance(error, dict):
        return str(error.get("message") or error)
    return str(error) if error else None


def _retry_after(headers: Mapping[str, str]) -> float:
    try:
        return max(0.0, float(headers.get("retry-after") or 0))
    except ValueError:
        return 0.0
