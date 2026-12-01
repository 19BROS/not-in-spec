"""Deterministic L0 recognition and L1 recall (SPEC §6.10)."""

import json

from notinspec.runner.executor import Evaluation
from notinspec.runner.fence import strip_code_fence
from notinspec.runner.provider import Completion
from notinspec.tasks.models import (
    CHOICE_LABELS,
    ChoiceReference,
    DefaultReference,
    ExistsReference,
    PathReference,
    RequiredParametersReference,
    TestItem,
)

EVALUATOR_VERSION = 1
_INSTRUCTIONS = {
    "exists": "Reply with only yes or no.",
    "choice": "Reply with only A, B, C or D.",
    "path": "Reply with only the qualified path.",
    "default": "Reply with only the default value as written in the API.",
    "required-parameters": 'Reply with only a JSON array of names, for example ["name"], or [].',
}


def recall_prompt(item: TestItem, paraphrase: int, option_order: tuple[str, ...] | None) -> str:
    prompt = item.model_prompt(
        paraphrase=paraphrase - 1 if paraphrase else None, option_order=option_order
    )
    options = [f"{option.label}. {option.text}" for option in prompt.options]
    return "\n".join(
        [f"Project: {item.project}", prompt.text, *options, "", _INSTRUCTIONS[item.question_kind]]
    )


def evaluate_recall(
    item: TestItem, completion: Completion, option_order: tuple[str, ...] | None
) -> Evaluation:
    evaluator = "l0-exact" if item.level == "L0" else "l1-recall"
    if completion.refusal:
        return _invalid(evaluator, "provider returned a refusal")
    if completion.finish_reason in {"length", "content_filter", "json_validate_failed"}:
        return _invalid(evaluator, f"incomplete output ({completion.finish_reason})")
    answer = strip_code_fence(completion.content or "").strip()
    if not answer:
        return _invalid(evaluator, "empty answer")

    score: float
    detail: dict[str, object]
    match item.reference:
        case ExistsReference(exists=exists):
            if answer.lower() not in {"yes", "no"}:
                return _invalid(evaluator, "expected yes or no")
            actual = answer.lower() == "yes"
            score, detail = float(actual == exists), {"expected": exists, "actual": actual}
        case ChoiceReference() as reference:
            if answer.upper() not in CHOICE_LABELS:
                return _invalid(evaluator, "expected one A–D label")
            actual_id = reference.option_id(answer.upper(), option_order)
            score = float(actual_id == reference.correct_id)
            detail = {"expected": reference.correct_id, "actual": actual_id}
        case PathReference(path=path):
            actual_text = _unquote_code(answer)
            if not all(part.isidentifier() for part in actual_text.split(".")):
                return _invalid(evaluator, "expected a qualified path")
            score, detail = float(actual_text == path), {"expected": path, "actual": actual_text}
        case DefaultReference(value=value):
            actual_text = _unquote_code(answer)
            if not actual_text:
                return _invalid(evaluator, "empty default value")
            score, detail = float(actual_text == value), {"expected": value, "actual": actual_text}
        case RequiredParametersReference(names=names):
            try:
                parsed = json.loads(answer)
            except ValueError:
                return _invalid(evaluator, "expected a JSON array of parameter names")
            if not isinstance(parsed, list) or any(
                not isinstance(name, str) or not name.isidentifier() for name in parsed
            ):
                return _invalid(evaluator, "expected a JSON array of parameter names")
            expected, actual_names = set(names), set(parsed)
            shared, union = expected & actual_names, expected | actual_names
            score = len(shared) / len(union) if union else 1.0
            detail = {
                "expected": sorted(expected),
                "actual": sorted(actual_names),
                "missing": sorted(expected - actual_names),
                "unexpected": sorted(actual_names - expected),
            }
        case _:
            raise ValueError(f"no L0/L1 evaluator for {item.question_kind}")
    return Evaluation(
        evaluator, EVALUATOR_VERSION, score, "success" if score == 1.0 else "wrong-answer", detail
    )


def _unquote_code(text: str) -> str:
    # A single inline Markdown wrapper is presentation. Python quotes inside it are data.
    if text.startswith("`") and text.endswith("`") and "`" not in text[1:-1]:
        return text[1:-1]
    return text


def _invalid(evaluator: str, reason: str) -> Evaluation:
    return Evaluation(evaluator, EVALUATOR_VERSION, 0.0, "invalid-format", {"reason": reason})
