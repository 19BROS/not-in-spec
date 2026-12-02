"""NLI on the remote GPU server (github.com/19BROS/NLI-inference, SPEC §6.4).

The server runs the same pinned model as `TransformersNli`, on a CUDA GPU, behind an
OpenAI-compatible chat-completions API: the user message holds the pairs as JSON
({"pairs": [{"premise", "hypothesis"}]}), the answer holds their scores as JSON
({"model_id", "revision", "dtype", "device", "scores": [{"entailment", "neutral",
"contradiction", "truncated"}]}). So `OpenAICompatProvider` calls it like any LLM, and a LiteLLM
proxy can sit in front of it. The server has no logic of ours: premises, the decision rule and
what a decision means stay here.

Grounding decisions are recorded with MODEL_ID and REVISION, so an answer that names another
model or revision is an error, never a score. The server computes in float16 where the GPU has
tensor cores; its acceptance tests check that it gives the same labels as float32 on CPU on 719
recorded pairs (all but near ties).
"""

import json
import logging
import os
import time
from collections.abc import Callable, Sequence
from typing import Any

from notinspec.nli.bench import SAMPLE
from notinspec.nli.local import MODEL_ID, REVISION, NliUnavailable, TransformersNli
from notinspec.nli.scores import NliModel, NliScores
from notinspec.runner.openai_compat import OpenAICompatProvider, ProviderConfig
from notinspec.runner.provider import (
    ChatRequest,
    Completion,
    Message,
    Provider,
    ProviderError,
    TransientError,
)

log = logging.getLogger(__name__)

URL_ENV = "NLI_BASE_URL"  # e.g. https://nli.example.org/v1; unset = the local CPU model
KEY_ENV = "NLI_API_KEY"
MODEL_ENV = "NLI_MODEL"  # the served name, or the alias a LiteLLM proxy gives it
SERVED_MODEL = "nli-deberta-v3-large"
REQUEST_PAIRS = 64  # pairs per request; the server accepts up to 256
ATTEMPTS = 3  # a network error or a 5xx is retried, with 2 s and 4 s pauses


class RemoteNli:
    """NliModel on the GPU server. One request per `request_pairs` pairs, one at a time."""

    def __init__(
        self,
        provider: Provider,
        model: str = SERVED_MODEL,
        *,
        request_pairs: int = REQUEST_PAIRS,
        attempts: int = ATTEMPTS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if request_pairs < 1 or attempts < 1:
            raise ValueError("request_pairs and attempts must be at least 1")
        self.model_id = MODEL_ID
        self.revision = REVISION
        self.model = model
        self.request_pairs = request_pairs
        self.attempts = attempts
        self._provider = provider
        self._sleep = sleep
        self.server: dict[str, Any] = {}  # dtype and device of the last answer, for logs

    @classmethod
    def from_env(cls) -> "RemoteNli":
        url = os.environ.get(URL_ENV, "").strip().rstrip("/")
        if not url:
            raise NliUnavailable(f"{URL_ENV} is not set")
        config = ProviderConfig(
            name="nli",
            base_url=url,
            api_key_env=KEY_ENV,
            per_minute=0,  # no client-side limiter: our own server
            per_day=0,
            per_model_limits=False,
            timeout=120.0,
        )
        try:
            provider = OpenAICompatProvider.from_env(config)
        except ProviderError as e:
            raise NliUnavailable(f"NLI server {url}: {e}") from e
        return cls(provider, os.environ.get(MODEL_ENV, "").strip() or SERVED_MODEL)

    def load(self) -> None:
        """Scores one pair, so an unreachable or wrong server stops a run before any LLM call."""
        self.score(SAMPLE[:1])
        log.info("NLI server: %s on %s", self.server.get("dtype"), self.server.get("device"))

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        out: list[NliScores] = []
        for start in range(0, len(pairs), self.request_pairs):
            out += self._request(pairs[start : start + self.request_pairs])
        return out

    def _request(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        body = {"pairs": [{"premise": p, "hypothesis": h} for p, h in pairs]}
        content = json.dumps(body, ensure_ascii=False)
        request = ChatRequest(self.model, (Message("user", content),), temperature=0.0)
        for attempt in range(1, self.attempts + 1):
            try:
                completion = self._provider.complete(request)
                break
            except TransientError as e:
                if attempt == self.attempts:
                    raise NliUnavailable(f"NLI server, {attempt} attempts: {e}") from e
                log.warning("NLI server: %s; retrying", e)
                self._sleep(2.0**attempt)
            except ProviderError as e:
                raise NliUnavailable(f"NLI server: {e}") from e
        return self._parse(completion, len(pairs))

    def _parse(self, completion: Completion, expected: int) -> list[NliScores]:
        try:
            answer = json.loads(completion.content or "")
            if answer.get("model_id") != self.model_id or answer.get("revision") != self.revision:
                raise NliUnavailable(
                    f"NLI server runs {answer.get('model_id')}@{answer.get('revision')}, not "
                    f"{self.model_id}@{self.revision}"
                )
            scores = [
                NliScores(
                    float(s["entailment"]),
                    float(s["neutral"]),
                    float(s["contradiction"]),
                    bool(s["truncated"]),
                )
                for s in answer["scores"]
            ]
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            raise NliUnavailable(f"NLI server: unexpected answer: {e}") from e
        if len(scores) != expected:
            raise NliUnavailable(f"NLI server: {len(scores)} scores for {expected} pairs")
        self.server = {"dtype": answer.get("dtype"), "device": answer.get("device")}
        return scores


def load_nli() -> NliModel:
    """The NLI model of a run, loaded: the GPU server when NLI_BASE_URL is set, else the local
    CPU model (SPEC §6.4). Either one fails here, before any LLM call, when it cannot work."""
    model: RemoteNli | TransformersNli
    model = RemoteNli.from_env() if os.environ.get(URL_ENV, "").strip() else TransformersNli()
    model.load()
    return model
