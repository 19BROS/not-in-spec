"""Classify L3 answers after the Python adapter has normalized their calls.

An import path the docs name only in cross-reference titles (`documented-alias`, issue #87) is
not an error: the call is judged like one written with the documented path, and the paths go to
`detail["documented_aliases"]`.

A member the docs do not document on the class, but which may come from one of its undocumented
bases (`UnresolvedCall.bases`, issue #88: `HTTPConnectionPool.request` from `RequestMethods`),
is not a hallucinated API either. It goes to `detail["undocumented_inherited"]`, and the rest of
the comparison decides the category (usually `wrong-symbol`: the documented call is missing).
"""

from collections.abc import Sequence
from dataclasses import asdict
from typing import Literal

from packaging.version import Version

from notinspec.adapters.canonical import canonical_json
from notinspec.adapters.python.calls import Value
from notinspec.adapters.python.normalize import CallRecord, NormalizedCalls
from notinspec.inventory import Change, Inventory, parse_version
from notinspec.results import Category
from notinspec.runner.executor import Evaluation

_EVALUATOR = "l3-call-comparison"
# 2: `documented-alias` is no hallucination and no argument difference (#87);
# 3: a member that may come from an undocumented base is no hallucination (#88)
_VERSION = 3
_NOTES = frozenset({"documented-alias"})  # issue kinds that do not make a call wrong


def evaluate_calls(
    answer: NormalizedCalls | None,
    expected: Sequence[CallRecord],
    inventory: Inventory,
    *,
    docs_version: str | None = None,
    parse_error: str | None = None,
) -> Evaluation:
    """Compare the ordered project calls and their bound arguments; never execute the answer."""
    if not expected:
        raise ValueError("the L3 reference must contain at least one API call")
    if answer is None:
        return _result("invalid-format", {"reason": parse_error or "the answer did not parse"})

    known = {symbol.path for symbol in inventory.symbols}
    packages = {path.split(".")[0] for path in known}
    detail: dict[str, object] = {
        "expected_symbols": [call.symbol for call in expected],
        "actual_symbols": [call.symbol for call in answer.calls],
        "actual_calls": [asdict(call) for call in answer.calls],
    }
    if aliases := sorted(
        {i.detail for call in answer.calls for i in call.issues if i.kind == "documented-alias"}
    ):
        detail["documented_aliases"] = aliases
    names: set[tuple[str, str | None]] = set()
    for call in answer.calls:
        names.add((call.symbol, None))
        names.update((call.symbol, arg.name) for arg in call.args)
        names.update(
            (call.symbol, issue.detail)
            for issue in call.issues
            if issue.kind == "unknown-parameter"
        )
    unknown_paths = {
        path
        for unresolved in answer.unresolved
        if unresolved.reason == "not-in-inventory"
        and not unresolved.bases
        and (path := unresolved.path or unresolved.symbol).split(".")[0] in packages
    }
    if inherited := [
        {"symbol": call.path or call.symbol, "bases": list(call.bases)}
        for call in answer.unresolved
        if call.bases
    ]:
        detail["undocumented_inherited"] = inherited
    names.update((path, None) for path in unknown_paths)
    if change := _deprecated(inventory.changes, names, docs_version):
        return _result(
            "deprecated-api",
            detail | {"change": asdict(change)},
            "removed" if change.kind == "removed" else "deprecated",
        )

    invented = [
        {"symbol": call.symbol, "kind": issue.kind, "detail": issue.detail}
        for call in answer.calls
        for issue in call.issues
        if issue.kind in {"unknown-parameter", "wrong-module"}
    ]
    invented.extend(
        {"symbol": path, "kind": "unknown-symbol", "detail": path}
        for path in sorted(unknown_paths | {call.symbol for call in answer.calls} - known)
    )
    if invented:
        return _result("hallucinated-api", detail | {"hallucinations": invented})
    if not answer.calls:
        if any(call.candidates and set(call.candidates) & known for call in answer.unresolved):
            return _result("wrong-symbol", detail | {"reason": "ambiguous documented API call"})
        return _result(
            "api-bypass", detail | {"reason": "no documented API call was detected in the answer"}
        )
    if detail["expected_symbols"] != detail["actual_symbols"]:
        return _result("wrong-symbol", detail)

    actual_indices = {call.index: position for position, call in enumerate(answer.calls)}
    expected_indices = {call.index: position for position, call in enumerate(expected)}
    diffs = [
        position
        for position, (got, want) in enumerate(zip(answer.calls, expected, strict=True))
        if any(issue.kind not in _NOTES for issue in got.issues)
        or got.unmapped
        or _arguments(got, actual_indices) != _arguments(want, expected_indices)
    ]
    if diffs:
        return _result("wrong-arguments", detail | {"different_calls": diffs})
    return _result("success", detail)


def _deprecated(
    changes: Sequence[Change], names: set[tuple[str, str | None]], docs_version: str | None
) -> Change | None:
    version = parse_version(docs_version) if docs_version else None
    latest: dict[tuple[str, str | None], tuple[tuple[Version, int], Change]] = {}
    for change in changes:
        key = (change.symbol, change.parameter)
        if key not in names:
            continue
        changed = parse_version(change.version)
        if changed is None or (version is not None and changed > version):
            continue
        # A re-addition retires an older removal or deprecation.
        rank = changed, {"deprecated": 0, "removed": 1, "added": 2}[change.kind]
        if key not in latest or rank > latest[key][0]:
            latest[key] = rank, change
    active = [entry[1] for entry in latest.values() if entry[1].kind in {"removed", "deprecated"}]
    return min(
        active,
        key=lambda change: (change.kind != "removed", change.symbol, change.parameter or ""),
        default=None,
    )


def _arguments(
    call: CallRecord, indices: dict[int, int]
) -> dict[tuple[str, str | None], tuple[tuple[object, ...], ...]]:
    return {
        (arg.name, arg.parameter): tuple(_value(value, indices) for value in arg.values)
        for arg in call.args
    }


def _value(value: Value, indices: dict[int, int]) -> tuple[object, ...]:
    if value.kind == "literal":
        return value.kind, canonical_json(value.literal)
    if value.kind == "call" and value.call in indices:
        return value.kind, indices[value.call], value.attrs
    if value.kind == "import":
        return value.kind, value.path
    return value.kind, value.source


def _result(
    category: Category,
    detail: dict[str, object],
    deprecated_kind: Literal["deprecated", "removed"] | None = None,
) -> Evaluation:
    return Evaluation(
        _EVALUATOR, _VERSION, float(category == "success"), category, detail, deprecated_kind
    )
