"""L2 evaluation (SPEC §6.10, design §6): the model's answer, with the question it was asked,
against the claim. The LLM judge for `unclear` answers comes after the live demo.

- jev (`NLI_PROVIDER=jev`, the NLI is a `JevNli`, wrapped or not): `jev-grade` grades the
  answer correct / wrong / unclear. A `correct` grade stands only if jev NLI (premise
  "Q: … A: …", hypothesis the claim) also says entailment; otherwise the answer is `unclear`, for
  the judge. `wrong` and `unclear` stay as graded (run 014 amendment 2, run 017).
- the local model (`NLI_PROVIDER=local`): NLI alone, entailment / contradiction / neutral →
  correct / wrong / unclear.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from notinspec.jev.grade import Grade, JevGrade
from notinspec.jev.nli import JevNli
from notinspec.nli import NliModel, NliScores, NliVersion
from notinspec.tasks.l2 import premise
from notinspec.tasks.models import ClaimReference, TestItem

# bump when an outcome can change for the same answer and scores (premise shape, mapping, the
# jev-grade question); 2: jev-grade with `correct` confirmed by jev NLI (SCRUM-103)
L2_EVAL_VERSION = 2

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
    # the NLI decision: the local model's, or with jev the confirmation of a `correct` grade
    # (None when jev graded the answer wrong or unclear: no confirmation was asked)
    scores: NliScores | None
    nli: NliVersion | None
    grade: Grade | None = None  # jev's grade; None on the local model and for invalid-format
    eval_version: int = L2_EVAL_VERSION


def jev_of(nli: NliModel) -> JevNli | None:
    """The run's `JevNli`, also under a wrapper that keeps the model it wraps in `inner` (the
    `CachedNli` of #153 reuses NLI scores across runs, SCRUM-105); None on the local model."""
    model: object = nli
    while not isinstance(model, JevNli) and (inner := getattr(model, "inner", None)) is not None:
        model = inner
    return model if isinstance(model, JevNli) else None


def uses_jev_grade(nli: NliModel) -> bool:
    """jev grades the answers when the run's NLI is jev."""
    return jev_of(nli) is not None


def evaluate_l2(answers: Sequence[L2Answer], nli: NliModel) -> list[L2Result]:
    """One result per answer, in input order. Non-empty answers are graded (jev) or scored
    (local) in one batch; with jev, the `correct` grades are then confirmed in one batch."""
    claims: list[str] = []
    for a in answers:
        if not isinstance(a.item.reference, ClaimReference):
            raise ValueError(f"not an L2 item: {a.item.id}")
        claims.append(a.item.reference.claim)
    asked = [i for i, a in enumerate(answers) if a.answer.strip()]
    premises = {i: premise(answers[i].question, answers[i].answer) for i in asked}
    decided: dict[int, _Decision]
    if (jev := jev_of(nli)) is not None:
        decided = _jev_grade(nli, JevGrade.of(jev), answers, claims, premises)
    else:
        scored = nli.score([(premises[i], claims[i]) for i in asked]) if asked else []
        local = NliVersion.of(nli)
        decided = {
            i: (OUTCOME_OF_LABEL[nli.decision_rule.decide(s)], s, local, None)
            for i, s in zip(asked, scored, strict=True)
        }
    results: list[L2Result] = []
    for i, a in enumerate(answers):
        if i not in decided:
            results.append(L2Result(a.item.id, "invalid-format", None, None, None))
            continue
        outcome, scores, nli_version, grade = decided[i]
        results.append(L2Result(a.item.id, outcome, premises[i], scores, nli_version, grade))
    return results


type _Decision = tuple[L2Outcome, NliScores | None, NliVersion | None, Grade | None]


def _jev_grade(
    nli: NliModel,
    grader: JevGrade,
    answers: Sequence[L2Answer],
    claims: Sequence[str],
    premises: dict[int, str],
) -> dict[int, _Decision]:
    """`nli` confirms the `correct` grades: the run's NLI as given, so a wrapper that caches
    scores reuses its confirmations."""
    asked = list(premises)
    triples = [(answers[i].question, answers[i].answer, claims[i]) for i in asked]
    grades = dict(zip(asked, grader.grade(triples) if asked else [], strict=True))
    to_confirm = [i for i in asked if grades[i].choice == "correct"]
    scored = nli.score([(premises[i], claims[i]) for i in to_confirm]) if to_confirm else []
    confirmations = dict(zip(to_confirm, scored, strict=True))
    version = NliVersion.of(nli) if to_confirm else None
    decided: dict[int, _Decision] = {}
    for i in asked:
        grade = grades[i]
        if i not in confirmations:
            decided[i] = (grade.choice, None, None, grade)
            continue
        s = confirmations[i]
        confirmed = nli.decision_rule.decide(s) == "entailment"
        decided[i] = ("correct" if confirmed else "unclear", s, version, grade)
    return decided
