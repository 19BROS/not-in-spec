"""L2 comprehension in the executor: the prompt, and the answer graded against the claim (SPEC
§6.10): jev-grade with `correct` confirmed by jev NLI, or NLI alone on the local model.
`notinspec.tasks.l2_eval` decides the outcome; this maps it to an `Evaluation`.

A jev that does not answer pauses the run (`EvaluatorUnavailable`, as with NLI off), and a later
pass goes on; the item is never stored as `not-evaluated`. A spent jev budget (`CostCapReached`)
ends the run with an error instead: the budget is per run and kept in memory, so a paused run
would only wait for its retry deadline."""

import logging
from dataclasses import asdict

from notinspec.jev.client import CostCapReached, JevError
from notinspec.nli import NliModel
from notinspec.results import Category
from notinspec.runner.executor import Evaluation, EvaluatorUnavailable
from notinspec.runner.provider import Completion
from notinspec.tasks.l2_eval import (
    L2_EVAL_VERSION,
    L2Answer,
    L2Outcome,
    evaluate_l2,
    uses_jev_grade,
)
from notinspec.tasks.models import TestItem

log = logging.getLogger(__name__)

EVALUATOR = "l2-nli"  # the local model: NLI alone
JEV_EVALUATOR = "l2-jev-grade"  # jev-grade, `correct` confirmed by jev NLI
_INSTRUCTION = "Answer in one short sentence, without explanation."
CATEGORY_OF_OUTCOME: dict[L2Outcome, Category] = {
    "correct": "success",
    "wrong": "wrong-answer",
    "unclear": "unclear",  # the LLM judge will decide these after the live demo
    "invalid-format": "invalid-format",
}


def comprehension_prompt(
    item: TestItem, paraphrase: int, option_order: tuple[str, ...] | None
) -> str:
    prompt = item.model_prompt(
        paraphrase=paraphrase - 1 if paraphrase else None, option_order=option_order
    )
    return "\n".join([f"Project: {item.project}", prompt.text, "", _INSTRUCTION])


def evaluate_comprehension(
    item: TestItem,
    nli: NliModel,
    completion: Completion,
    option_order: tuple[str, ...] | None,
    paraphrase: int = 0,
) -> Evaluation:
    """One answer: one NLI call, or with jev a grade and, for `correct`, its confirmation. The
    question is the wording the model was asked: the task text (`paraphrase` 0) or paraphrase
    `paraphrase - 1`, so the grade and the premise match what the model read."""
    if item.level != "L2":
        raise ValueError(f"not an L2 item: {item.id}")
    evaluator = JEV_EVALUATOR if uses_jev_grade(nli) else EVALUATOR
    if completion.refusal:
        return _invalid(evaluator, "provider returned a refusal")
    if completion.finish_reason in {"length", "content_filter", "json_validate_failed"}:
        return _invalid(evaluator, f"incomplete output ({completion.finish_reason})")
    answer = (completion.content or "").strip()
    if not answer:
        return _invalid(evaluator, "empty answer")
    try:
        (result,) = evaluate_l2([L2Answer(item, _asked(item, paraphrase), answer)], nli)
    except CostCapReached:
        raise
    except JevError as error:
        # the reason is public (shown on the web); jev's own text stays in the log
        log.warning("L2 evaluation of %s: jev did not answer: %s", item.id, error)
        raise EvaluatorUnavailable(
            "L2 evaluation waits for jev (the NLI on the FIIT proxy), which did not answer"
        ) from error
    category = CATEGORY_OF_OUTCOME[result.outcome]
    detail = {
        "premise": result.premise,
        "scores": asdict(result.scores) if result.scores else None,
        "nli": asdict(result.nli) if result.nli else None,
    }
    if result.grade is not None:  # jev: the grade; `scores` and `nli` confirm a `correct`
        detail["grade"] = asdict(result.grade)
    score = 1.0 if category == "success" else 0.0
    return Evaluation(evaluator, result.eval_version, score, category, detail)


def _asked(item: TestItem, paraphrase: int) -> str:
    return item.wording.paraphrases[paraphrase - 1] if paraphrase else item.wording.text


def _invalid(evaluator: str, reason: str) -> Evaluation:
    return Evaluation(evaluator, L2_EVAL_VERSION, 0.0, "invalid-format", {"reason": reason})
