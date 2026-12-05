"""`JevGrade`: jev grades an L2 answer against its claim (SPEC §6.10, `jev-grade`).

One 3-way `choice`, correct / wrong / unclear, with E's labelling definition word for word, on the
string state `Question: … Answer: … Reference claim: …`. It is the question run 014 measured as
`JevGrade` (`experiments/nli/runs/014-larger-eval/common.py`), asked on `/v1/systemone` like
`JevNli`'s V0 (run 015: same labels as on `/v1/decisions` for 285 of 290 pairs). L2 evaluation
confirms a `correct` grade with `JevNli` (run 014, amendment 2; run 017).

The wording is frozen with the code: a changed question changes the grades, so it bumps
`L2_EVAL_VERSION`.
"""

import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal

from notinspec.claims.store import CallLog
from notinspec.jev.client import Budget, JevAnswer, JevClient, JevError
from notinspec.jev.nli import JevNli, call_of

type GradeLabel = Literal["correct", "wrong", "unclear"]

GRADES: tuple[GradeLabel, ...] = ("correct", "wrong", "unclear")
QUESTION = "grade"
# run 014's `GRADE_INSTRUCTIONS` and `GRADE_CHOICES` (amendment 1), word for word
INSTRUCTIONS = "Grade the answer (with its question) against the claim as the reference."
GRADE: dict[str, Any] = {
    "type": "choice",
    "instructions": INSTRUCTIONS,
    "criteria": {
        "correct": "it gives the claim's fact",
        "wrong": "it gives a different or incompatible answer",
        "unclear": "no real answer (refusal, docs do not say, evasive, incomplete or not "
        "judgeable from the claim)",
    },
}


def grade_state(question: str, answer: str, claim: str) -> str:
    """Run 014's `input`: its premise `Question: … Answer: …`, then the claim."""
    return f"Question:\n{question}\n\nAnswer:\n{answer}\n\nReference claim:\n{claim}"


@dataclass(frozen=True)
class Grade:
    """jev's grade of one answer, recorded with the L2 result."""

    choice: GradeLabel
    probabilities: dict[str, float] = field(hash=False)
    answered_model: str  # the model that answered, e.g. `typesafe/jev-1.14-20261014`


class JevGrade:
    """Grades (question, answer, claim) triples. Shares the run's client, call log and budget
    with the `JevNli` it is made from (`of`). Each distinct triple is asked once per instance."""

    def __init__(
        self,
        client: JevClient,
        *,
        run_id: str,
        calls: CallLog,
        budget: Budget,
        workers: int | None = None,
    ) -> None:
        self.client, self.run_id, self.calls, self.budget = client, run_id, calls, budget
        self.workers = workers or client.config.workers
        self._cache: dict[tuple[str, str, str], Grade] = {}
        self._lock = threading.Lock()

    @classmethod
    def of(cls, nli: JevNli) -> "JevGrade":
        return cls(nli.client, run_id=nli.run_id, calls=nli.calls, budget=nli.budget,
                   workers=nli.workers)  # fmt: skip

    def grade(self, triples: Sequence[tuple[str, str, str]]) -> list[Grade]:
        todo = [t for t in dict.fromkeys(triples) if t not in self._cache]
        if todo:
            pool = ThreadPoolExecutor(self.workers, thread_name_prefix="jev-grade")
            try:
                for triple, grade in zip(todo, pool.map(self._ask, todo), strict=True):
                    self._cache[triple] = grade
            finally:  # a failed triple: the ones not started yet are never sent
                pool.shutdown(wait=True, cancel_futures=True)
        return [self._cache[t] for t in triples]

    def _ask(self, triple: tuple[str, str, str]) -> Grade:
        answer = self.client.ask(
            grade_state(*triple),
            {QUESTION: GRADE},
            budget=self.budget,
            on_attempt=lambda attempt: self.calls.append(call_of(self.run_id, QUESTION, attempt)),
            check=_readable,  # an unreadable answer is logged with its reason
        )
        return grade_of(answer.answers[QUESTION], answer.model)


def _readable(answer: JevAnswer) -> None:
    grade_of(answer.answers[QUESTION], answer.model)


def grade_of(answer: dict[str, Any], model: str) -> Grade:
    """jev's choice is the grade, as in run 014; the probabilities are kept as given."""
    choice = answer.get("choice")
    probabilities = answer.get("probabilities")
    if choice not in GRADES or not isinstance(probabilities, dict):
        raise JevError(f"jev's grade has no grade choice or no probabilities: {answer}")
    try:
        p: dict[str, float] = {g: float(probabilities.get(g, 0.0)) for g in GRADES}
    except (TypeError, ValueError) as e:
        raise JevError(f"jev's grade probabilities are not numbers: {probabilities}") from e
    return Grade(choice, p, model)
