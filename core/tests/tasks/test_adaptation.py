"""Deterministic adaptation from complete literal example calls; no model calls."""

import json
from dataclasses import replace

import pytest

from notinspec.adapters.canonical import canonical_json
from notinspec.chunking import Document, chunk_document
from notinspec.inventory import (
    Conflict,
    Constraint,
    Inventory,
    Parameter,
    Signature,
    Source,
    Symbol,
)
from notinspec.pipeline import generation_input
from notinspec.tasks import GenerationResult, ReferenceCall, dumps, loads
from notinspec.tasks.adaptation import adaptations
from notinspec.tasks.l3 import generate_l3

SOURCE = (Source("signature", "api"),)


def parameter(default="10", constraints=(), type_="int"):
    return Parameter(
        "timeout",
        "keyword_only",
        False,
        SOURCE,
        type=type_,
        default=default,
        constraints=constraints,
    )


def candidates(value, p):
    call = ReferenceCall("pkg.connect", (("timeout", (value,)),))
    return list(adaptations(call, Signature((p,), SOURCE)))


def test_back_to_default_and_constraint_endpoint_when_default_was_used():
    p = parameter(constraints=(Constraint("range", SOURCE, minimum="0", maximum="120"),))
    assert candidates(30, p)[0].args == (("timeout", (10,)),)
    assert candidates(10, p)[0].args == (("timeout", (0,)),)


def test_enum_and_exclusive_bounds_never_invent_an_interior_value():
    p = parameter("1", (Constraint("enum", SOURCE, values=("1", "3")),))
    assert candidates(1, p)[0].args == (("timeout", (3,)),)
    p = parameter("0", (Constraint("range", SOURCE, minimum="0", exclusive_minimum=True),))
    assert candidates(2, p) == []


@pytest.mark.parametrize("value", [True, "ten", {}, 500])
def test_invalid_or_unsupported_base_never_produces_reference(value):
    p = parameter(constraints=(Constraint("range", SOURCE, minimum="0", maximum="120"),))
    assert candidates(value, p) == []


def test_all_unchanged_arguments_must_be_valid_and_required_arguments_present():
    p = parameter()
    required = Parameter("host", "positional_or_keyword", True, SOURCE, type="str")
    sig = Signature((required, p), SOURCE)
    assert not list(adaptations(ReferenceCall("pkg.connect", (("timeout", (20,)),)), sig))
    bad = ReferenceCall("pkg.connect", (("host", (3,)), ("timeout", (20,))))
    assert not list(adaptations(bad, sig))
    good = replace(bad, args=(("host", ("example.com",)), ("timeout", (20,))))
    changed = list(adaptations(good, sig))
    assert len(changed) == 1 and dict(changed[0].args)["host"] == ("example.com",)


def given(code="import pkg\npkg.connect(timeout=30)"):
    chunks = chunk_document(Document("guide.md", f"# API\n```python\n{code}\n```"), project="pkg")
    source = (Source("signature", chunks[0].section_id),)
    p = replace(parameter(), sources=source)
    symbol = Symbol("pkg.connect", "function", source, (Signature((p,), source),))
    return generation_input(Inventory((symbol,)), (), chunks, "pkg", "snapshot")


def test_generated_adaptation_roundtrip_determinism_and_frozen_reuse():
    g = given()
    result = generate_l3(g)
    items = [i for i in result.items if i.operator == "adaptation"]
    assert len(items) == 1
    item = items[0]
    assert dict(item.reference.calls[0].args)["timeout"] == (10,)
    assert item.source_example_id == g.examples[0][0].id
    assert any(s.type == "signature" for s in item.sources)
    assert loads(dumps(result)) == result == generate_l3(g)
    frozen = replace(item, wording=replace(item.wording, writer="frozen-review"))
    assert frozen in generate_l3(replace(g, existing=(frozen,))).items
    assert loads(dumps(GenerationResult((item,), ()))).items == (item,)


def test_adaptation_must_not_copy_a_call_from_any_example():
    g = given("import pkg\npkg.connect(timeout=30)\npkg.connect(timeout=10)")
    result = generate_l3(g)
    assert not any(i.operator == "adaptation" for i in result.items)
    assert any(s.reason == "already-in-example" for s in result.skipped)


def test_adaptation_deduplicates_bases_and_preserves_input_order_independence():
    g = given(
        "import pkg\npkg.connect(timeout=30)\n```\n\n```python\nimport pkg\npkg.connect(timeout=30)"
    )
    result = generate_l3(g)
    items = [i for i in result.items if i.operator == "adaptation"]
    assert len(items) == 1
    assert items[0].source_example_id == min(e.id for e, _ in g.examples)
    assert result == generate_l3(replace(g, examples=tuple(reversed(g.examples))))
    assert any(
        s.question_kind == "adaptation" and s.reason == "duplicate-reference"
        for s in result.skipped
    )


def test_ambiguous_signature_conflicts_and_missing_example_are_conservative():
    g = given()
    symbol = g.inventory.symbols[0]
    other = replace(
        symbol.signatures[0],
        parameters=(replace(symbol.signatures[0].parameters[0], default="20"),),
    )
    overloaded = replace(symbol, signatures=(*symbol.signatures, other))
    assert not any(
        i.operator == "adaptation"
        for i in generate_l3(replace(g, inventory=Inventory((overloaded,)))).items
    )
    conflict = Conflict("pkg.connect(timeout)", "default", "10", "20", symbol.sources)
    assert not any(
        i.operator == "adaptation" for i in generate_l3(replace(g, conflicts=(conflict,))).items
    )
    assert not any(i.operator == "adaptation" for i in generate_l3(given("pass")).items)


def test_schema_upgrade_keeps_legacy_items_and_identity_but_requires_v5_for_adaptation():
    result = generate_l3(given())
    exported = json.loads(dumps(result))
    assert exported["schema_version"] == 5
    exported["schema_version"] = 4
    with pytest.raises(ValueError, match="schema 5"):
        loads(json.dumps(exported))
    ordinary = GenerationResult(tuple(i for i in result.items if i.operator != "adaptation"), ())
    legacy = json.loads(dumps(ordinary))
    legacy["schema_version"] = 4
    assert loads(json.dumps(legacy)) == ordinary
    assert canonical_json(ordinary.items) == canonical_json(loads(json.dumps(legacy)).items)


def test_multiple_kwargs_bindings_skip_instead_of_crashing_generation():
    g = given()
    symbol = g.inventory.symbols[0]
    sig = symbol.signatures[0]
    kwargs = Parameter("kwargs", "var_keyword", False, symbol.sources)
    symbol = replace(symbol, signatures=(replace(sig, parameters=(*sig.parameters, kwargs)),))
    chunks = chunk_document(
        Document(
            "guide.md", "# API\n```python\nimport pkg\npkg.connect(timeout=30, a=1, b=2)\n```"
        ),
        project="pkg",
    )
    g = generation_input(Inventory((symbol,)), (), chunks, "pkg", "snapshot")
    result = generate_l3(g)
    assert not any(i.operator == "adaptation" for i in result.items)
    assert any(s.reason == "unsupported-argument-binding" for s in result.skipped)
