"""MVP L3 copy, adaptation and variation, based on the contract agreed in PR #109.

One target call, current-snapshot literal arguments, deterministic references and
template wording. No runtime execution, LLM or approval of generated candidates.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from notinspec.adapters.canonical import canonical_json
from notinspec.adapters.python import CallRecord
from notinspec.inventory import active_changes
from notinspec.tasks.adaptation import adaptations
from notinspec.tasks.models import (
    CallsReference,
    GenerationResult,
    ReferenceCall,
    SkippedTask,
    Subject,
    TestItem,
)
from notinspec.tasks.profile import build_l3_profiles
from notinspec.tasks.text import TemplateWriter
from notinspec.tasks.values import select_parameter_value

if TYPE_CHECKING:
    from notinspec.pipeline import GenerationInput


def reference_call(call: CallRecord) -> ReferenceCall:
    """Discard adapter positions/diagnostics; retain JSON values and their order."""
    if (
        call.issues
        or call.unmapped
        or any(v.kind != "literal" for a in call.args for v in a.values)
    ):
        raise ValueError("call must have clean literal arguments")
    return ReferenceCall(
        call.symbol,
        tuple((a.parameter or a.name, tuple(v.literal for v in a.values)) for a in call.args),
    )


def generate_l3(given: GenerationInput) -> GenerationResult:
    version = given.context.version_for("L3")
    retired = active_changes(given.inventory.changes, given.context.comparison_version)
    profiles = build_l3_profiles(given.inventory, given.examples, conflicts=given.conflicts)
    examples = {e.id: (e, records) for e, records in given.examples}
    symbols = {s.path: s for s in given.inventory.symbols}
    frozen: dict[str, TestItem] = {}
    for item in given.existing:
        if item.id in frozen and frozen[item.id] != item:
            raise ValueError("different frozen items have the same identity")
        frozen[item.id] = item
    items: dict[str, TestItem] = {}
    references: set[tuple[str, bytes]] = set()
    skipped: list[SkippedTask] = []

    def skip(symbol: str, operator: str, reason: str) -> None:
        skipped.append(SkippedTask(symbol, operator, reason))

    def add(
        call: ReferenceCall,
        operator: Literal["copy", "adaptation", "variation"],
        example_id: str | None,
    ) -> None:
        from notinspec.inventory import Source

        # Check the final reference, not just its base: variation may introduce a
        # retired parameter. A class/module change also retires its members, even
        # if a removed parent no longer has a Symbol in the current inventory.
        parts = call.symbol.split(".")
        names: list[tuple[str, str | None]] = [
            (".".join(parts[:end]), None) for end in range(1, len(parts) + 1)
        ]
        names.extend((call.symbol, name) for name, _ in call.args)
        for name in names:
            if change := retired.get(name):
                skip(call.symbol, operator, f"{change.kind}-api")
                return
        symbol = symbols[call.symbol]
        sources: tuple[Source, ...]
        if example_id is not None:
            example = examples[example_id][0]
            sources = (Source("example", example.section_id),)
            if operator != "copy":
                sources += symbol.sources
        else:
            sources = symbol.sources
        sections = {s.section_id for s in sources if s.section_id is not None}
        chunks = sorted(
            (c for c in given.chunks if c.section_id in sections),
            key=lambda c: (c.section_id, c.part, c.id),
        )
        if not chunks or sections - {c.section_id for c in chunks}:
            skip(call.symbol, operator, "source-sections-missing")
            return
        reference = CallsReference(Subject(call.symbol), (call,))
        key = (operator, canonical_json(reference))
        if key in references:
            skip(call.symbol, operator, "duplicate-reference")
            return
        # Profiles sort bases by example ID, then call index. Keep the first
        # usable source per operator, independently of the input examples' order.
        references.add(key)
        item = TestItem(
            project=given.context.project,
            chunk_id=chunks[0].id,
            chunk_ids=tuple(c.id for c in chunks),
            level="L3",
            question_kind="calls",
            reference=reference,
            sources=sources,
            wording=TemplateWriter().write_call(call),
            input_snapshot_hash=given.context.input_snapshot_hash,
            docs_version=given.context.docs_version,
            generator_version=given.context.generator_version,
            operator_version=version,
            operator=operator,
            source_example_id=example_id,
        )
        items[item.id] = frozen.get(item.id, item)

    # Compare against every clean literal call, including name/variable-resolved
    # examples that are not eligible as generation bases themselves.
    observed: set[bytes] = set()
    for _, records in given.examples:
        for call in records.calls:
            try:
                observed.add(canonical_json(reference_call(call)))
            except ValueError:
                continue

    for profile in profiles:
        symbol = symbols[profile.symbol]
        if profile.copy.state != "candidate":
            skip(symbol.path, "copy", profile.copy.reason)
        for base in profile.copy_calls:
            records = examples[base.example_id][1]
            call = next(c for c in records.calls if c.index == base.call_index)
            try:
                add(reference_call(call), "copy", base.example_id)
            except ValueError as error:
                skip(symbol.path, "copy", str(error))
        adapted = False
        for base in profile.copy_calls:
            if len(symbol.signatures) != 1 or 0 not in profile.signature_indices:
                skip(symbol.path, "adaptation", "no-unambiguous-reliable-signature")
                break
            call = next(c for c in examples[base.example_id][1].calls if c.index == base.call_index)
            if call.signature != 0:
                skip(symbol.path, "adaptation", "signature-binding-missing")
                continue
            try:
                base_call = reference_call(call)
            except ValueError:
                skip(symbol.path, "adaptation", "unsupported-argument-binding")
                continue
            for candidate in adaptations(base_call, symbol.signatures[0]):
                if canonical_json(candidate) in observed:
                    skip(symbol.path, "adaptation", "already-in-example")
                    continue
                add(candidate, "adaptation", base.example_id)
                adapted = True
        if not adapted:
            skip(symbol.path, "adaptation", "no-supported-argument-change")
        if profile.variation.state != "candidate":
            skip(symbol.path, "variation", profile.variation.reason)
        for target in profile.variation_parameters:
            signature = symbol.signatures[target.signature_index]
            if len(symbol.signatures) != 1:
                skip(symbol.path, "variation", "ambiguous-overloads")
                continue
            parameter = next(p for p in signature.parameters if p.name == target.parameter)
            if parameter.kind == "positional_only":
                skip(symbol.path, "variation", "positional-only-variation-not-supported")
                continue
            selected = select_parameter_value(parameter)
            if selected.value is None:
                skip(symbol.path, "variation", selected.reason)
                continue
            if target.base is None:
                base_call = ReferenceCall(symbol.path, ())
                source_id = None
            else:
                source_id = target.base.example_id
                base_call = reference_call(
                    next(
                        c for c in examples[source_id][1].calls if c.index == target.base.call_index
                    )
                )
            if parameter.name in dict(base_call.args):
                skip(symbol.path, "variation", "parameter-already-supplied")
                continue
            args = (*base_call.args, (parameter.name, (selected.value.literal,)))
            try:
                add(replace(base_call, args=args), "variation", source_id)
            except ValueError as error:
                skip(symbol.path, "variation", str(error))
    if not profiles:
        skip(given.context.project, "L3", "no-api-symbols")
    return GenerationResult(
        tuple(sorted(items.values(), key=lambda i: i.id)),
        tuple(sorted(set(skipped), key=canonical_json)),
    )
