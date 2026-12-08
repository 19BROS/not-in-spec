"""Classify Python L3 answers against their frozen, literal reference calls."""

from collections.abc import Sequence
from dataclasses import asdict, replace
from typing import Literal

from notinspec.adapters.canonical import canonical_json
from notinspec.adapters.python import ApiIndex, CallRecord, hallucinations, read_answer
from notinspec.adapters.python.answer import ANSWER_ADAPTER_VERSION, AnswerCalls, Hallucination
from notinspec.inventory import Change, active_changes
from notinspec.results import Category
from notinspec.runner.executor import Evaluation
from notinspec.runner.provider import Completion
from notinspec.tasks.l3 import reference_call
from notinspec.tasks.models import CallsReference, ReferenceCall, TestItem

_EVALUATOR = "l3-call-comparison"
# Version 5 with answer adapter 1: the reference's own API is allowed (review of #170).
_VERSION = 4 + ANSWER_ADAPTER_VERSION
_NOTES = frozenset({"documented-alias"})


def usage_prompt(item: TestItem, paraphrase: int, option_order: tuple[str, ...] | None) -> str:
    prompt = item.model_prompt(
        paraphrase=paraphrase - 1 if paraphrase else None, option_order=option_order
    )
    return f"Project: {item.project}\n{prompt.text}\n\nReply with Python code."


def evaluate_usage(
    item: TestItem,
    api: ApiIndex,
    changes: Sequence[Change],
    completion: Completion,
    _option_order: tuple[str, ...] | None,
    _paraphrase: int = 0,
) -> Evaluation:
    reference = item.reference
    if not isinstance(reference, CallsReference):
        raise ValueError(f"no L3 evaluator for {item.question_kind}")
    if completion.refusal:
        return _result("invalid-format", {"reason": "provider returned a refusal"})
    if completion.finish_reason in {"length", "content_filter", "json_validate_failed"}:
        return _result(
            "invalid-format",
            {
                "reason": f"incomplete output ({completion.finish_reason})",
                "finish_reason": completion.finish_reason,
            },
        )
    return evaluate_calls(
        read_answer(completion.content, api),
        reference.calls[0],
        api,
        changes,
        docs_version=item.docs_version,
    )


def evaluate_calls(
    answer: AnswerCalls,
    expected: ReferenceCall,
    api: ApiIndex,
    changes: Sequence[Change] = (),
    *,
    docs_version: str | None = None,
) -> Evaluation:
    """One block can solve the task. Incorrect API names still count across all blocks."""
    if answer.status != "ok":
        return _result("invalid-format", {"reason": answer.error or "the answer did not parse"})

    invented: dict[tuple[str, str, str], Hallucination] = {}
    for issue in hallucinations(answer, api):
        invented.setdefault((issue.kind, issue.symbol, issue.detail), issue)

    detail: dict[str, object] = {
        "expected_symbols": [expected.symbol],
        "actual_symbols": [call.symbol for call in answer.calls],
        "actual_calls": [asdict(call) for call in answer.calls],
    }
    if aliases := sorted(
        {i.detail for call in answer.calls for i in call.issues if i.kind == "documented-alias"}
    ):
        detail["documented_aliases"] = aliases
    if inherited := [
        {"symbol": call.path or call.symbol, "bases": list(call.bases)}
        for call in answer.unresolved
        if call.bases
    ]:
        detail["undocumented_inherited"] = inherited
    if invented:
        detail["hallucinations"] = [asdict(issue) for issue in invented.values()]

    names: set[tuple[str, str | None]] = set()
    for call in answer.calls:
        names.add((call.symbol, None))
        names.update((call.symbol, arg.name) for arg in call.args)
        names.update(
            (call.symbol, issue.detail)
            for issue in call.issues
            if issue.kind == "unknown-parameter"
        )
    names.update((name, None) for kind, name, _ in invented if kind == "symbol")
    # A generated task can require an old name (see #183). Do not penalize the
    # model for using a name the reference itself asks it to use.
    names.discard((expected.symbol, None))
    names.difference_update((expected.symbol, name) for name, _ in expected.args)
    if change := _deprecated(changes, names, docs_version):
        return _result(
            "deprecated-api",
            detail | {"change": asdict(change)},
            "removed" if change.kind == "removed" else "deprecated",
        )

    if invented:
        return _result("hallucinated-api", detail)
    if not answer.calls:
        if any(set(call.candidates) & api.symbols.keys() for call in answer.unresolved):
            return _result("wrong-symbol", detail | {"reason": "ambiguous documented API call"})
        return _result(
            "api-bypass", detail | {"reason": "no documented API call was detected in the answer"}
        )

    matching = []
    for block, (first, last) in enumerate(answer.block_lines, start=1):
        for call in answer.calls:
            if call.symbol == expected.symbol and first <= call.line <= call.end_line <= last:
                if _matches(call, expected):
                    return _result("success", detail | {"matching_block": block})
                matching.append(call.index)
    if matching:
        return _result("wrong-arguments", detail | {"different_calls": matching})
    return _result("wrong-symbol", detail)


def _matches(call: CallRecord, expected: ReferenceCall) -> bool:
    # The generator and evaluator use the same normalized literal-argument shape.
    cleaned = replace(
        call, issues=tuple(issue for issue in call.issues if issue.kind not in _NOTES)
    )
    try:
        actual = reference_call(cleaned)
    except ValueError:
        return False
    return canonical_json(actual) == canonical_json(expected)


def _deprecated(
    changes: Sequence[Change], names: set[tuple[str, str | None]], docs_version: str | None
) -> Change | None:
    active = [c for key, c in active_changes(changes, docs_version).items() if key in names]
    return min(
        active,
        key=lambda change: (change.kind != "removed", change.symbol, change.parameter or ""),
        default=None,
    )


def _result(
    category: Category,
    detail: dict[str, object],
    deprecated_kind: Literal["deprecated", "removed"] | None = None,
) -> Evaluation:
    return Evaluation(
        _EVALUATOR, _VERSION, float(category == "success"), category, detail, deprecated_kind
    )
