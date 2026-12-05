"""`JevNli`: jev as an `NliModel`, with run 012's V0 question (SPEC §6.4, `experiments/nli`).

The state is one string, `Premise: … Hypothesis: …`, and the one question is a 3-way `choice`,
decided by argmax like the local cross-encoder. K2, K5a, the L2 self-check, the confirmation in
L2 evaluation and the unsupported check use it (runs 012–014; run 015 found the same labels on
`/v1/systemone` as on `/v1/decisions` for 285 of 290 pairs, and nothing better than V0 for this
3-way question).

One `JevNli` per run: it logs every request to the run's call log (role `decision`) and charges
the run's budget. The wording is frozen with the code: a changed question changes the decisions,
so it bumps the version of every stage that uses it.
"""

import hashlib
import json
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from notinspec.claims.store import CallLog, LlmCall
from notinspec.jev.client import Budget, JevAnswer, JevAttempt, JevClient, JevError
from notinspec.nli.scores import ARGMAX, LABELS, NliScores

ROLE = "decision"  # `db.models.LLM_ROLES`
QUESTION = "nli"
# run 012's V0, word for word (runs 012–015)
INSTRUCTIONS = (
    "Natural language inference. Does the premise entail the hypothesis (the hypothesis "
    "follows from the premise alone), contradict it (they cannot both be true), or neither "
    "(neutral)?"
)
V0: dict[str, Any] = {
    "type": "choice",
    "instructions": INSTRUCTIONS,
    "criteria": {label: None for label in LABELS},
}
NOT_ANSWERED = "not answered yet"  # `revision` before the first answer


def v0_state(premise: str, hypothesis: str) -> str:
    return f"Premise:\n{premise}\n\nHypothesis:\n{hypothesis}"


# the question as sent, for `nli.cache`: another wording, spec or state is another key
FORM = hashlib.sha256(
    json.dumps(
        {"question": QUESTION, "spec": V0, "state": v0_state("{premise}", "{hypothesis}")},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
).hexdigest()[:16]


class JevNli:
    """NliModel on jev's V0 question. Each distinct pair is asked once per instance."""

    decision_rule = ARGMAX

    def __init__(
        self,
        client: JevClient,
        *,
        run_id: str,
        calls: CallLog,
        budget: Budget,
        workers: int | None = None,
    ) -> None:
        self.model_id = client.config.model
        self.client, self.run_id, self.calls, self.budget = client, run_id, calls, budget
        self.workers = workers or client.config.workers
        self._lock = threading.Lock()
        self._answered: dict[str, None] = {}  # models that answered, in order
        self._cache: dict[tuple[str, str], NliScores] = {}

    @property
    def score_version(self) -> str:
        """What the scores depend on besides `model_id` (jev's alias), for `nli.cache`."""
        return f"{QUESTION}:{FORM}"

    @property
    def revision(self) -> str:
        """jev is not pinned (the alias may move to another model): the models that answered
        this run so far, comma-separated. Each decision also carries its own."""
        with self._lock:
            return ",".join(self._answered) or NOT_ANSWERED

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        todo = [p for p in dict.fromkeys(pairs) if p not in self._cache]
        if todo:
            pool = ThreadPoolExecutor(self.workers, thread_name_prefix="jev")
            try:
                for pair, scores in zip(todo, pool.map(self._ask, todo), strict=True):
                    self._cache[pair] = scores
            finally:  # a failed pair: the pairs not started yet are never sent
                pool.shutdown(wait=True, cancel_futures=True)
        return [self._cache[p] for p in pairs]

    def _ask(self, pair: tuple[str, str]) -> NliScores:
        answer = self.client.ask(
            v0_state(*pair),
            {QUESTION: V0},
            budget=self.budget,
            on_attempt=self._log,
            check=_readable,  # an unreadable answer is logged with its reason
        )
        with self._lock:
            self._answered.setdefault(answer.model, None)
        scores = scores_of(answer.answers[QUESTION], answer.model)
        return replace(scores, prompt_hash=answer.prompt_hash)  # `nli_score` links the call

    def _log(self, attempt: JevAttempt) -> None:
        self.calls.append(
            LlmCall(
                run_id=self.run_id,
                role=ROLE,
                extractor=QUESTION,
                chunk_id=None,
                model=attempt.request["model"],
                prompt_hash=attempt.prompt_hash,
                request=attempt.request,
                response=attempt.response,
                error=attempt.error,
                time=attempt.time,
                cost_usd=attempt.cost_usd,
            )
        )


def _readable(answer: JevAnswer) -> None:
    scores_of(answer.answers[QUESTION], answer.model)


def scores_of(answer: dict[str, Any], model: str) -> NliScores:
    """A V0 `choice` answer as scores. When the probabilities tie (or disagree with the choice),
    jev's choice wins, as in runs 013–014: the scores become 1 for it and 0 for the rest."""
    choice = answer.get("choice")
    probabilities = answer.get("probabilities")
    if choice not in LABELS or not isinstance(probabilities, dict):
        raise JevError(f"jev's V0 answer has no label choice or no probabilities: {answer}")
    try:
        p = {label: float(probabilities.get(label, 0.0)) for label in LABELS}
    except (TypeError, ValueError) as e:
        raise JevError(f"jev's V0 probabilities are not numbers: {probabilities}") from e
    scores = NliScores(p["entailment"], p["neutral"], p["contradiction"], answered_model=model)
    if ARGMAX.decide(scores) != choice:
        ent, neu, con = (1.0 if label == choice else 0.0 for label in LABELS)
        scores = NliScores(ent, neu, con, answered_model=model)
    return scores
