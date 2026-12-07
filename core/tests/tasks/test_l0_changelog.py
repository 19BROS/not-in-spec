"""Changelog removals are review candidates, never unreviewed MCQ evidence (#70)."""

from collections import Counter
from dataclasses import replace

from notinspec.chunking import Document, chunk_document
from notinspec.inventory import Change, Inventory, Parameter, Signature, Source, Symbol
from notinspec.tasks import ChoiceReference, ExistsReference, GenerationContext, dumps, loads
from notinspec.tasks.l0 import balance_l0, generate_l0

CHUNKS = chunk_document(
    Document("api.md", "# API\nCurrent API.\n\n# Changelog\nRemoved the old API."), project="pkg"
)
SIGNATURE = (Source("signature", CHUNKS[0].section_id),)
CHANGELOG = (Source("changelog", CHUNKS[1].section_id),)
CONTEXT = GenerationContext("pkg", "2.0", "snapshot")


def given():
    symbols = tuple(
        Symbol(f"pkg.live{n}", "function", SIGNATURE, (Signature((), SIGNATURE),)) for n in range(4)
    )
    changes = tuple(Change(f"pkg.old{n}", "removed", "2.0", CHANGELOG) for n in range(3))
    return Inventory(symbols, changes)


def generate(inventory=None, **kwargs):
    return generate_l0(inventory or given(), context=CONTEXT, chunks=CHUNKS, **kwargs)


def pending(result):
    return tuple(i for i in result.items if i.sources == CHANGELOG)


def test_removals_reach_review_as_versioned_changelog_candidates():
    result = generate()
    candidates = pending(result)
    assert {i.reference.subject.symbol for i in candidates} == {f"pkg.old{n}" for n in range(3)}
    assert all(
        isinstance(i.reference, ExistsReference) and not i.reference.exists for i in candidates
    )
    assert all(i.reference.tested_version == "2" for i in candidates)
    assert loads(dumps(result)) == result
    # Frozen text does not turn a candidate into approved MCQ evidence.
    assert generate(existing=result.items) == result


def test_unreviewed_removals_are_not_mcq_distractors():
    result = generate()
    assert not any(
        o.text.startswith("pkg.old")
        for i in result.items
        if isinstance(i.reference, ChoiceReference)
        for o in i.reference.options
    )
    assert generate(approved_removals={"unrelated-id"}) == result


def test_mcq_requires_review_of_the_exact_existence_item():
    first = generate()
    approved = {i.id for i in pending(first)}
    result = generate(approved_removals=approved)
    choices = [i.reference for i in result.items if isinstance(i.reference, ChoiceReference)]
    assert choices and all(
        {o.text for o in ref.options if o.id != ref.correct_id} == {f"pkg.old{n}" for n in range(3)}
        for ref in choices
    )
    # Approval is tied to version, subject, chunk and operator identity, not a bare API name.
    new_version = generate_l0(
        given(),
        context=replace(CONTEXT, docs_version="2.1"),
        chunks=CHUNKS,
        approved_removals=approved,
    )
    assert not any(
        o.text.startswith("pkg.old")
        for i in new_version.items
        if isinstance(i.reference, ChoiceReference)
        for o in i.reference.options
    )


def test_review_filter_then_balance_keeps_the_approved_classes_equal():
    result = generate()
    candidates = pending(result)
    # A rejected low-confidence 'no' is removed before selecting the benchmark.
    approved = [i for i in result.items if i not in candidates or i == candidates[0]]
    selected = balance_l0(approved)
    counts = Counter(
        i.reference.exists for i in selected if isinstance(i.reference, ExistsReference)
    )
    assert counts[True] == counts[False] > 0
    assert candidates[0] in selected and not set(candidates[1:]) & set(selected)
    assert balance_l0(reversed(approved)) == selected
    assert [i for i in selected if isinstance(i.reference, ChoiceReference)] == [
        i for i in approved if isinstance(i.reference, ChoiceReference)
    ]
    # With no surviving 'no' evidence, do not freeze a yes-only benchmark.
    only_yes = [
        i for i in approved if isinstance(i.reference, ExistsReference) and i.reference.exists
    ]
    assert balance_l0(only_yes) == ()


def test_future_removals_readditions_and_snapshot_contradictions_stay_out():
    inventory = given()
    for changes in (
        tuple(replace(c, version="3.0") for c in inventory.changes),
        tuple(replace(c, version="next") for c in inventory.changes),
        (*inventory.changes, *(replace(c, kind="added") for c in inventory.changes)),
        tuple(replace(c, symbol="pkg.live0") for c in inventory.changes),
    ):
        assert not pending(generate(replace(inventory, changes=changes)))


def test_parameter_removal_keeps_changelog_provenance():
    signature = Signature((Parameter("active", "keyword_only", False, SIGNATURE),), SIGNATURE)
    symbol = Symbol("pkg.connect", "function", SIGNATURE, (signature,))
    change = Change("pkg.connect", "removed", "2.0", CHANGELOG, parameter="old")
    result = generate(Inventory((symbol,), (change,)))
    (item,) = pending(result)
    assert item.reference.subject.symbol == "pkg.connect"
    assert item.reference.subject.parameter == "old" and item.reference.exists is False
    assert item.sources == CHANGELOG
