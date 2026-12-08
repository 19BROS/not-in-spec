"""OpenAI-compatible chat completions (Groq, OpenRouter), mapped onto the Provider contract."""

import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC
from email.utils import parsedate_to_datetime
from functools import partial
from typing import Any, NoReturn

import httpx2

from notinspec.runner.provider import (
    ChatRequest,
    Completion,
    MalformedResponse,
    ModelUnavailable,
    PromptRejected,
    ProviderError,
    QuotaExhausted,
    RateLimited,
    RequestTimeout,
    TransientError,
)
from notinspec.runner.ratelimit import Limiters, RateLimiter, TokenBudget

# 498: Groq flex tier over capacity
_TRANSIENT_STATUS = frozenset({408, 498, 500, 502, 503, 504, 520, 522, 524, 529})
# a timeout reported by the server (LiteLLM's `Timeout` is 408, a gateway's 504, Cloudflare's
# 524): the request reached the model, so it is retried only once, like the client's own timeout
_TIMEOUT_STATUS = frozenset({408, 504, 524})
_GONE_CODES = frozenset({"model_not_found", "model_decommissioned"})
# OpenRouter says it only in the message; a bare 404 (wrong base URL) is a config error instead
# LiteLLM (FIIT proxy) says "Invalid model name passed in model=..." with HTTP 400, checked live
_GONE_MESSAGES = ("not a valid model", "no endpoints found", "invalid model name")
# Groq rejects a best-effort json_schema answer that fails the schema with HTTP 400 and this code
SCHEMA_FAILED = "json_validate_failed"


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    base_url: str
    api_key_env: str
    # client-side budget; per model (Groq, SPEC §8) or one for the whole account (OpenRouter)
    per_minute: int
    per_day: int
    per_model_limits: bool
    # models known to accept response_format json_schema, for providers whose /models doesn't say
    structured_output_models: frozenset[str] = frozenset()
    default_model: str | None = None  # model under test when none is named
    headers: Mapping[str, str] = field(default_factory=dict)
    timeout: float = 120.0  # seconds per request
    # the only models this provider may be asked; None = any. A request for another model fails
    # before it is sent
    allowed_models: frozenset[str] | None = None
    # models that reject a `temperature` (the request is sent without one)
    no_temperature_models: frozenset[str] = frozenset()

    token_budgets: Mapping[str, TokenBudget] = field(default_factory=dict)

    def limiters(
        self, *, clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep
    ) -> Limiters:
        """Fresh limiters, keyed the way this provider counts. Share one per API account."""
        new = partial(RateLimiter, self.per_minute, self.per_day, clock=clock, sleep=sleep)
        return Limiters(
            new,
            per_model=self.per_model_limits,
            model_limiters={
                model: partial(new, tokens=budget) for model, budget in self.token_budgets.items()
            },
        )


GROQ = ProviderConfig(
    name="groq",
    base_url="https://api.groq.com/openai/v1",
    api_key_env="GROQ_API_KEY",
    # 1000/day measured from x-ratelimit-* headers (2026-11-17); 30/min from Groq's docs.
    per_minute=30,
    per_day=1000,
    per_model_limits=True,
    # console.groq.com/docs/structured-outputs, read 2026-11-17; qwen confirmed live the same day,
    # `models --probe` checks the rest
    structured_output_models=frozenset(
        {
            "openai/gpt-oss-20b",
            "openai/gpt-oss-120b",
            "openai/gpt-oss-safeguard-20b",
            "qwen/qwen3.8-27b",
            "meta-models/muse-spark-open",
        }
    ),
    default_model="qwen/qwen3.8-27b",  # the only model under test for now (SPEC §8)
    token_budgets={
        "qwen/qwen3.8-27b": TokenBudget(8000, output_per_minute=1000, per_day=200_000),
    },
)

# The evaluation requests use a smaller completion cap than the older Groq claim extractor.
# Scope the backup model's local token budget to evaluation so that path can still ask Groq.
GROQ_EVALUATION = replace(
    GROQ,
    token_budgets={
        **GROQ.token_budgets,
        # Published Free Plan limits. The organization may have different limits.
        "openai/gpt-oss-20b": TokenBudget(8000, per_day=200_000),
    },
)

OPENROUTER = ProviderConfig(
    name="openrouter",
    base_url="https://openrouter.ai/api/v1",
    api_key_env="OPENROUTER_API_KEY",
    per_minute=20,
    per_day=50,
    per_model_limits=False,
    headers={"X-Title": "notinspec"},
)

# The faculty's LiteLLM proxy (fiit-ba.github.io/docs/litellm-quickstart, read 2026-11-21). One key
# for the whole team, with a budget the paid models (Claude, GPT, OpenRouter) draw from;
# `openrouter-free` may log prompts. The local models did not change the key's spend, so they are
# allowed, and of the paid ones only `gpt-6-luna-fiit` (the second claim extractor and a model
# under test, ~$0.125 / $0.50 per million tokens, team decision 2026-12-07),
# `deepseek-v4.1-flash-openrouter` (a model under test, decision 2026-12-08) and
# `claude-haiku-5.5-fiit` (team decision 2026-12-03; the proxy's Anthropic account has had no
# credit since 2026-12-06; SPEC §8). The proxy publishes no rate limits: the limiter is a guess. A
# request waited up to 85 s in the queue of the shared server, and a long reasoning answer ran
# past 10 minutes.
FIIT = ProviderConfig(
    name="fiit",
    base_url="https://litellm.blockfinlab.xyz/v1",
    api_key_env="FIIT_API_KEY",
    per_minute=20,
    per_day=5000,
    per_model_limits=True,
    # the local ones confirmed live 2026-11-21 (`Retry`, valid JSON from both), Luna 2026-12-07,
    # DeepSeek 2026-12-08 (`models --probe`: ok)
    structured_output_models=frozenset(
        {
            "qwen3.8-flash-next",
            "gemma4-26b-a4b-hpc",
            "claude-haiku-5.5-fiit",
            "gpt-6-luna-fiit",
            "deepseek-v4.1-flash-openrouter",
        }
    ),
    timeout=900.0,
    allowed_models=frozenset(
        {
            "qwen3.8-flash-next",
            "gemma4-26b-a4b-hpc",
            "claude-haiku-5.5-fiit",
            "gpt-6-luna-fiit",
            "deepseek-v4.1-flash-openrouter",
        }
    ),
    # checked live 2026-12-03: HTTP 400 "anthropic does not support parameters: ['temperature']"
    no_temperature_models=frozenset({"claude-haiku-5.5-fiit"}),
)

# the models under test of every hosted run (SPEC §8, decision 2026-12-08); their request
# settings are in `pipeline.model_under_test`
FIIT_MODELS_UNDER_TEST = ("qwen3.8-flash-next", "gpt-6-luna-fiit", "deepseek-v4.1-flash-openrouter")

PROVIDERS = {c.name: c for c in (GROQ, OPENROUTER, FIIT)}


@dataclass(frozen=True)
class ModelInfo:
    id: str
    context_length: int | None
    structured_output: bool  # accepts response_format with a JSON schema


class OpenAICompatProvider:
    def __init__(
        self,
        config: ProviderConfig,
        api_key: str,
        *,
        timeout: float | None = None,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self._timeout = config.timeout if timeout is None else timeout
        self._http = httpx2.Client(
            base_url=config.base_url,
            timeout=self._timeout,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}", **config.headers},
        )

    @classmethod
    def from_env(cls, config: ProviderConfig = GROQ) -> "OpenAICompatProvider":
        api_key = os.environ.get(config.api_key_env, "").strip()
        if not api_key:
            raise ProviderError(f"{config.api_key_env} is not set")
        return cls(config, api_key)

    def complete(self, request: ChatRequest) -> Completion:
        allowed = self.config.allowed_models
        if allowed is not None and request.model not in allowed:
            # not served to us: the extractor stops instead of failing chunk by chunk
            raise ModelUnavailable(
                f"{self.config.name}: model {request.model!r} is not allowed here; allowed: "
                f"{', '.join(sorted(allowed))} (other paid models share the team's budget, SPEC §8)"
            )
        payload = chat_payload(request)
        if request.model in self.config.no_temperature_models:
            del payload["temperature"]
        body, headers = self._exchange("POST", "/chat/completions", json=payload)
        try:
            completion = parse_completion(body, request.model)
        except ProviderError as error:
            error.raw = body
            raise
        return replace(completion, cost_usd=response_cost(headers, body))

    def list_models(self) -> list[ModelInfo]:
        """Active models. OpenRouter reports structured-output support; for Groq the config does."""
        data = self._send("GET", "/models").get("data")
        models = []
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            if item.get("active") is False:
                continue
            context = item.get("context_length", item.get("context_window"))
            params = item.get("supported_parameters") or []
            models.append(
                ModelInfo(
                    item["id"],
                    context if isinstance(context, int) else None,
                    "structured_outputs" in params
                    or item["id"] in self.config.structured_output_models,
                )
            )
        return sorted(models, key=lambda m: m.id)

    def _send(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        return self._exchange(method, url, **kwargs)[0]

    def _exchange(
        self, method: str, url: str, **kwargs: Any
    ) -> tuple[dict[str, Any], Mapping[str, str]]:
        """The response body and its headers (lower-case names)."""
        try:
            response = self._http.request(method, url, **kwargs)
        except httpx2.ReadTimeout as e:
            raise RequestTimeout(f"no answer within {self._timeout:g}s: {e}") from e
        except httpx2.TimeoutException as e:
            raise TransientError(f"timeout: {e}") from e
        except httpx2.TransportError as e:
            raise TransientError(f"transport error: {e}") from e

        status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            # e.g. an HTML 429 from a proxy in front of the API: its Retry-After still counts
            headers = {k.lower(): v for k, v in response.headers.items()}
            if 200 <= status < 300:
                raise MalformedResponse("response is not a JSON object")
            _raise_for(status if status >= 400 else 502, "response is not a JSON object", headers)
        error = body.get("error")
        if _schema_failed(error):
            # the model answered, just not in the schema: a result, not a failure
            return body, _lower(response.headers)
        if status >= 400 or error:
            try:
                _raise_error(status, error, response.headers)
            except ProviderError as failure:
                failure.raw = body
                raise
        return body, _lower(response.headers)


def _lower(headers: Mapping[str, str]) -> dict[str, str]:
    return {k.lower(): v for k, v in headers.items()}


def response_cost(headers: Mapping[str, str], body: Mapping[str, Any]) -> float | None:
    """What one answer cost in USD: `x-litellm-response-cost` (the FIIT proxy), else the body's
    `usage.cost` (OpenRouter); None when neither gives a finite, non-negative number."""
    usage = body.get("usage")
    for value in (
        headers.get("x-litellm-response-cost"),
        (usage or {}).get("cost") if isinstance(usage, dict) else None,
    ):
        if value is None or isinstance(value, bool):
            continue
        try:
            cost = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(cost) and cost >= 0:
            return cost
    return None


def chat_payload(request: ChatRequest) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": request.model,
        "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        "temperature": request.temperature,
    }
    if request.max_tokens is not None:
        payload["max_tokens"] = request.max_tokens
    if request.reasoning_effort is not None:
        payload["reasoning_effort"] = request.reasoning_effort
    if request.thinking is not None:
        payload["chat_template_kwargs"] = {"enable_thinking": request.thinking}
    if request.reasoning_enabled is not None:
        payload["reasoning"] = {"enabled": request.reasoning_enabled}
    if request.response_schema is not None:
        # best effort, not strict: strict needs every property required, and the answer's aren't
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "answer", "schema": request.response_schema},
        }
    return payload


def parse_completion(body: dict[str, Any], requested_model: str) -> Completion:
    """Turn a chat-completions body into a Completion. Also used to replay recorded bodies.

    A Groq schema failure becomes a Completion with the model's own output as content, so the
    answer parser judges it like any other malformed answer.
    """
    error = body.get("error")
    if isinstance(error, dict) and _schema_failed(error):
        generation = error.get("failed_generation")
        return Completion(
            content=generation if isinstance(generation, str) else None,
            refusal=None,
            finish_reason=SCHEMA_FAILED,
            model=str(body.get("model") or requested_model),
            raw=body,
        )
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise MalformedResponse("response has no choices")
    choice = choices[0]
    if error := choice.get("error"):
        _raise_error(502, error, {})
    message = choice.get("message")
    message = message if isinstance(message, dict) else {}
    content, refusal = message.get("content"), message.get("refusal")
    finish_reason = choice.get("finish_reason")
    return Completion(
        content=content if isinstance(content, str) else None,
        refusal=refusal if isinstance(refusal, str) and refusal else None,
        finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        model=str(body.get("model") or requested_model),
        raw=body,
    )


def _schema_failed(error: object) -> bool:
    return isinstance(error, dict) and error.get("code") == SCHEMA_FAILED


def _raise_error(status: int, error: object, headers: Mapping[str, str]) -> NoReturn:
    """`error` is {message, type, code}. OpenRouter's code is the HTTP status, sometimes sent
    with HTTP 200; Groq's is a string such as `model_decommissioned`."""
    info = error if isinstance(error, dict) else {}
    code = info.get("code")
    if isinstance(code, int) and code >= 400:
        status = code
    elif status < 400:
        status = 502
    message = str(info.get("message") or error or "unknown error")
    if isinstance(code, str) and code in _GONE_CODES:
        raise ModelUnavailable(f"HTTP {status}: {message}")
    # LiteLLM, once the key's budget is spent: HTTP 400, type `budget_exceeded`. It blocks every
    # model of the key, the free ones too, so the run pauses
    if info.get("type") == "budget_exceeded" or "budget has been exceeded" in message.lower():
        raise QuotaExhausted(f"HTTP {status}: {message}")
    merged = {k.lower(): v for k, v in headers.items()}
    metadata = info.get("metadata")
    if isinstance(metadata, dict):
        if isinstance(metadata.get("headers"), dict):
            merged |= {str(k).lower(): str(v) for k, v in metadata["headers"].items()}
        # OpenRouter's "Provider returned error" alone hides who failed and why; the upstream says
        if upstream := metadata.get("raw"):
            message += f" ({metadata.get('provider_name') or 'upstream'}: {str(upstream)[:300]})"
    _raise_for(status, message, merged)


def _raise_for(status: int, message: str, headers: Mapping[str, str]) -> NoReturn:
    detail = f"HTTP {status}: {message}"
    if status == 429:
        raise RateLimited(detail, retry_after=_retry_after(headers))
    if any(m in message.lower() for m in _GONE_MESSAGES):
        raise ModelUnavailable(detail)
    if status in _TIMEOUT_STATUS:
        raise RequestTimeout(detail)
    if status in _TRANSIENT_STATUS:
        raise TransientError(detail)
    if status in {400, 413, 422}:
        raise PromptRejected(detail)
    raise ProviderError(detail)


def _retry_after(headers: Mapping[str, str]) -> float | None:
    """Seconds to wait: `Retry-After` (seconds or an HTTP date; Groq sends it with every 429),
    else OpenRouter's `X-RateLimit-Reset` (epoch ms)."""
    if value := headers.get("retry-after"):
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            pass
        else:
            when = when if when.tzinfo else when.replace(tzinfo=UTC)
            return max(0.0, when.timestamp() - time.time())
    if reset := headers.get("x-ratelimit-reset"):
        try:
            return max(0.0, float(reset) / 1000 - time.time())
        except ValueError:
            pass
    return None
