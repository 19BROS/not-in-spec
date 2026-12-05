"""L2 evaluation (SPEC §6.10, design §6): the model's answer, with the question it was asked,
against the claim, by NLI. The LLM judge for `unclear` answers comes after the live demo."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from notinspec.nli import NliModel, NliScores, NliVersion
from notinspec.tasks.l2 import premise
from notinspec.tasks.models import ClaimReference, TestItem

# bump when an outcome can change for the same answer and scores (premise shape, mapping)
L2_EVAL_VERSION = 1

type L2Outcome = Literal["correct", "wrong", "unclear", "invalid-format"]

OUTCOME_OF_LABEL: dict[str, L2Outcome] = {
    "entailment": "correct",
    "contradiction": "wrong",
    "neutral": "unclear",
}


@dataclass(frozen=True)
class L2Answer:
    item: TestItem
    question: str  # the wording or paraphrase actually sent
    answer: str  # the model's answer text, as the executor parsed it


@dataclass(frozen=True)
class L2Result:
    item_id: str
    outcome: L2Outcome
    premise: str | None  # None for invalid-format
    scores: NliScores | None
    nli: NliVersion | None
    eval_version: int = L2_EVAL_VERSION


def evaluate_l2(answers: Sequence[L2Answer], nli: NliModel) -> list[L2Result]:
    """One result per answer, in input order; all non-empty answers go to NLI in one call."""
    claims: list[str] = []
    for a in answers:
        if not isinstance(a.item.reference, ClaimReference):
            raise ValueError(f"not an L2 item: {a.item.id}")
        claims.append(a.item.reference.claim)
    asked = [i for i, a in enumerate(answers) if a.answer.strip()]
    premises = {i: premise(answers[i].question, answers[i].answer) for i in asked}
    scored = nli.score([(premises[i], claims[i]) for i in asked]) if asked else []
    scores = dict(zip(asked, scored, strict=True))
    version = NliVersion.of(nli)
    results: list[L2Result] = []
    for i, a in enumerate(answers):
        if i not in scores:
            results.append(L2Result(a.item.id, "invalid-format", None, None, None))
            continue
        s = scores[i]
        outcome = OUTCOME_OF_LABEL[nli.decision_rule.decide(s)]
        results.append(L2Result(a.item.id, outcome, premises[i], s, version))
    return results
