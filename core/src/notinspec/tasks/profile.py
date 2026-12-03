"""L3 prerequisites per symbol (SPEC §6.6), not generated or approved tasks.

Use the inventory and *all* example call records of the same snapshot. Example-only
inventory additions must already be merged. The MVP verification rule is computed
from current-snapshot examples and literal calls.
These remain unapproved candidates; semantic round-trip QC is separate.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from notinspec.adapters.python.normalize import CALLABLE_KINDS, CallRecord
from notinspec.examples import Example, ExampleCallRecords, read_calls
from notinspec.inventory import Conflict, Inventory
from notinspec.tasks.generation import trusted
from notinspec.tasks.values import select_parameter_value

type Eligibility = Literal["candidate", "review-required", "unavailable"]


@dataclass(frozen=True)
class OperatorEligibility:
    state: Eligibility
    reason: str


@dataclass(frozen=True)
class ExampleCall:
    example_id: str
    call_index: int


@dataclass(frozen=True)
class VariationParameter:
    signature_index: int
    parameter: str
    base: ExampleCall | None = None  # None: signature has no required arguments


@dataclass(frozen=True)
class L3SymbolProfile:
    symbol: str
    signature_indices: tuple[int, ...]  # spec/signature evidence only
    example_ids: tuple[str, ...]  # observed, not necessarily verified
    copy_calls: tuple[ExampleCall, ...]
    used_parameters: tuple[str, ...]
    variation_parameters: tuple[VariationParameter, ...]
    copy: OperatorEligibility
    variation: OperatorEligibility


def build_l3_profiles(
    inventory: Inventory,
    examples: Sequence[tuple[Example, ExampleCallRecords]],
    *,
    conflicts: Sequence[Conflict] = (),
) -> tuple[L3SymbolProfile, ...]:
    """Return sorted prerequisites, without LLM calls, value selection or task creation.

    `candidate` means there is evidence to attempt the operator, not that an item
    can already be emitted. In particular variation still needs supported values,
    valid complete argument bindings and unambiguous overload selection.
    """
    by_id: dict[str, ExampleCallRecords] = {}
    parsed_ids: set[str] = set()
    for source, example in examples:
        if source.id != example.example_id:
            raise ValueError("example and call records disagree")
        raw = read_calls(source)
        if raw is not None and raw.status == "ok":
            parsed_ids.add(source.id)
        if example.example_id in by_id and by_id[example.example_id] != example:
            raise ValueError("different call records for the same example")
        by_id[example.example_id] = example
    calls: dict[str, list[tuple[str, CallRecord]]] = defaultdict(list)
    for example in by_id.values():
        for call in example.calls:
            calls[call.symbol].append((example.example_id, call))

    profiles = []
    for symbol in inventory.symbols:
        observed = calls[symbol.path]
        # Count usage even in an unverified/invalid example: it still appears in the docs.
        used = {a.parameter or a.name for _, call in observed for a in call.args}
        signatures = tuple(i for i, s in enumerate(symbol.signatures) if trusted(s.sources))
        copy_calls = tuple(
            sorted(
                {
                    ExampleCall(eid, call.index)
                    for eid, call in observed
                    if eid in parsed_ids and clean_literal_call(call)
                },
                key=lambda c: (c.example_id, c.call_index),
            )
        )
        parameters = tuple(
            VariationParameter(i, p.name, base)
            for i in signatures
            for base in (
                (None,)
                if not any(p.required for p in symbol.signatures[i].parameters)
                else tuple(
                    c
                    for c in copy_calls
                    if any(
                        eid == c.example_id and call.index == c.call_index and call.signature == i
                        for eid, call in observed
                    )
                )
            )
            for p in symbol.signatures[i].parameters
            if p.name not in used
            and p.kind not in ("var_positional", "var_keyword")
            and trusted(p.sources)
            and select_parameter_value(p).value is not None
        )
        sections = {s.section_id for s in symbol.sources if s.section_id}
        sections.update(
            s.section_id for sig in symbol.signatures for s in sig.sources if s.section_id
        )
        conflicted = any(
            c.subject == symbol.path
            or c.subject.startswith(symbol.path + "(")
            or any(s.section_id in sections for s in c.sources if s.section_id)
            for c in conflicts
        )
        copy = OperatorEligibility(
            "candidate" if copy_calls else "unavailable",
            "verified-example-call" if copy_calls else "no-verified-example-call",
        )
        if not signatures:
            variation = OperatorEligibility(
                "review-required" if symbol.signatures else "unavailable",
                "no-reliable-signature",
            )
        else:
            variation = OperatorEligibility(
                "candidate" if parameters else "unavailable",
                "unused-documented-parameter" if parameters else "no-unused-documented-parameter",
            )
        if symbol.kind not in CALLABLE_KINDS:
            copy = variation = OperatorEligibility("unavailable", "not-callable")
            copy_calls, parameters = (), ()
        elif conflicted:
            copy = variation = OperatorEligibility("review-required", "conflicting-inventory")
            copy_calls, parameters = (), ()
        profiles.append(
            L3SymbolProfile(
                symbol.path,
                signatures,
                tuple(sorted({eid for eid, _ in observed})),
                copy_calls,
                tuple(sorted(used)),
                parameters,
                copy,
                variation,
            )
        )
    return tuple(profiles)


def clean_literal_call(call: CallRecord) -> bool:
    """MVP verification rule agreed in #109, evaluated anew on every snapshot."""
    return (
        call.resolved_by in ("exact", "alias")
        and not call.issues
        and not call.unmapped
        and all(v.kind == "literal" for a in call.args for v in a.values)
    )
