"""Deterministic L0 recognition and L1 recall (SPEC §6.10)."""

import ast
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

EVALUATOR_VERSION = 3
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
    item: TestItem,
    completion: Completion,
    option_order: tuple[str, ...] | None,
    _paraphrase: int = 0,
) -> Evaluation:
    evaluator = "l0-exact" if item.level == "L0" else "l1-recall"
    raw = completion.content
    if completion.refusal:
        return _invalid(evaluator, raw, "provider returned a refusal")
    if completion.finish_reason in {"length", "content_filter", "json_validate_failed"}:
        return _invalid(evaluator, raw, f"incomplete output ({completion.finish_reason})")
    answer = _unquote(strip_code_fence(raw or "").strip())
    if not answer:
        return _invalid(evaluator, raw, "empty answer")

    score: float
    detail: dict[str, object]
    match item.reference:
        case ExistsReference(exists=exists):
            token = _plain_token(answer).lower()
            if token not in {"yes", "no"}:
                return _invalid(evaluator, raw, "expected yes or no")
            actual = token == "yes"
            score, detail = float(actual == exists), {"expected": exists, "actual": actual}
        case ChoiceReference() as reference:
            label = _plain_token(answer).upper()
            if len(label) == 3 and label[0] == "(" and label[2] == ")":
                label = label[1]
            if label not in CHOICE_LABELS:
                return _invalid(evaluator, raw, "expected one A–D label")
            actual_id = reference.option_id(label, option_order)
            score = float(actual_id == reference.correct_id)
            detail = {"expected": reference.correct_id, "actual": actual_id}
        case PathReference(path=path):
            actual_text = _plain_token(answer)
            if not all(part.isidentifier() for part in actual_text.split(".")):
                return _invalid(evaluator, raw, "expected a qualified path")
            score, detail = float(actual_text == path), {"expected": path, "actual": actual_text}
        case DefaultReference(value=value):
            score = float(_same_default(value, answer))
            detail = {"expected": value, "actual": answer}
        case RequiredParametersReference(names=names):
            try:
                parsed = json.loads(answer)
            except ValueError:
                return _invalid(evaluator, raw, "expected a JSON array of parameter names")
            if not isinstance(parsed, list) or any(
                not isinstance(name, str) or not name.isidentifier() for name in parsed
            ):
                return _invalid(evaluator, raw, "expected a JSON array of parameter names")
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
        evaluator,
        EVALUATOR_VERSION,
        score,
        "success" if score == 1.0 else "wrong-answer",
        detail | {"raw_answer": raw},
    )


def _same_default(expected: str, actual: str) -> bool:
    # Keep exact matches for symbolic or otherwise non-literal defaults.
    if expected == actual:
        return True
    try:
        return _literal_key(ast.literal_eval(expected)) == _literal_key(ast.literal_eval(actual))
    except (SyntaxError, ValueError, TypeError, RecursionError):
        return False


def _literal_key(value: object) -> tuple[type[object], object]:
    """Preserve each Python type, including nested types and unordered literals."""
    if isinstance(value, dict):
        return type(value), frozenset((_literal_key(k), _literal_key(v)) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return type(value), tuple(_literal_key(item) for item in value)
    if isinstance(value, set):
        return type(value), frozenset(_literal_key(item) for item in value)
    return type(value), value


def _unquote(text: str) -> str:
    # Only strip a wrapper around the whole value. Quotes inside a default are data.
    for marker in ("**", "`"):
        if len(text) > 2 * len(marker) and text.startswith(marker) and text.endswith(marker):
            value = text[len(marker) : -len(marker)]
            if marker not in value:
                text = value.strip()
    return text


def _plain_token(text: str) -> str:
    # A final period is presentation for a yes/no, letter or Python path only.
    value = text.removesuffix(".").rstrip()
    unwrapped = _unquote(value)
    return unwrapped.removesuffix(".").rstrip() if unwrapped != value else value


def _invalid(evaluator: str, raw: str | None, reason: str) -> Evaluation:
    return Evaluation(
        evaluator,
        EVALUATOR_VERSION,
        0.0,
        "invalid-format",
        {"reason": reason, "raw_answer": raw},
    )
