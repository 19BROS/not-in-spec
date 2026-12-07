import json
from dataclasses import replace
from pathlib import Path

import pytest

from notinspec.adapters.canonical import canonical_json
from notinspec.chunking import Document, chunk_blocks, chunk_document
from notinspec.inventory import Inventory, Parameter, Signature, Source, Symbol, build_inventory
from notinspec.pipeline import DEMO, generation_input, plan_items
from notinspec.sphinx import read_sphinx_xml
from notinspec.tasks import CallsReference, ReferenceCall, Subject, dumps, loads
from notinspec.tasks.l3 import generate_l3


def given(code="import pkg\npkg.connect('host')", *, required=True):
    chunks = chunk_document(Document("guide.md", f"# API\n```python\n{code}\n```"), project="pkg")
    sources = (Source("signature", chunks[0].section_id),)
    ps = (
        Parameter(
            "host",
            "positional_or_keyword",
            required,
            sources,
            default=None if required else "'localhost'",
        ),
        Parameter("enabled", "keyword_only", False, sources, type="bool", default="True"),
    )
    symbol = Symbol("pkg.connect", "function", sources, (Signature(ps, sources),))
    return generation_input(Inventory((symbol,)), (), chunks, "pkg", "snapshot")


def test_copy_variation_and_roundtrip():
    g = given()
    result = generate_l3(g)
    assert {i.operator for i in result.items} == {"copy", "variation"}
    copy = next(i for i in result.items if i.operator == "copy")
    variation = next(i for i in result.items if i.operator == "variation")
    assert copy.reference.calls[0].args == (("host", ("host",)),)
    assert variation.reference.calls[0].args == (("enabled", (False,)), ("host", ("host",)))
    assert copy.source_example_id == variation.source_example_id == g.examples[0][0].id
    assert copy.id != variation.id
    assert loads(dumps(result)) == result
    assert all(i.model_prompt().answer_format == "open" for i in result.items)
    assert all("False" in text for text in (variation.wording.text, *variation.wording.paraphrases))


def test_frozen_reuse_version_bump_and_changed_reference():
    g = given()
    result = generate_l3(g)
    item = result.items[0]
    frozen = replace(item, wording=replace(item.wording, writer="frozen-review"))
    reused = generate_l3(replace(g, existing=(frozen,)))
    assert frozen in reused.items
    bumped = generate_l3(
        replace(
            g,
            context=replace(g.context, operator_version=item.operator_version + 1),
            existing=result.items,
        )
    )
    assert not {i.id for i in result.items} & {i.id for i in bumped.items}
    changed = generate_l3(given("import pkg\npkg.connect('changed')"))
    assert not {i.id for i in result.items} & {i.id for i in changed.items}


def test_signature_only_and_no_supported_inputs():
    result = generate_l3(given("pass", required=False))
    assert len(result.items) == 1
    assert result.items[0].operator == "variation" and result.items[0].source_example_id is None
    assert not generate_l3(given("pass")).items
    assert not generate_l3(given("import pkg\npkg.connect(variable)")).items
    g = given()
    empty = generate_l3(replace(g, inventory=Inventory(()), examples=()))
    assert empty.skipped[0].reason == "no-api-symbols"
    missing = generate_l3(replace(g, chunks=()))
    assert not missing.items and any(s.reason == "source-sections-missing" for s in missing.skipped)


def test_pipeline_demo_cap_and_literals_only():
    code = "import pkg\n" + "\n".join(f"pkg.connect('{n}')" for n in range(20))
    g = given(code)
    plan = plan_items(g, replace(DEMO, levels=("L3",)))
    assert len(plan.items) == DEMO.per_level
    assert next(s for s in plan.levels if s.level == "L3").availability == "available"


def test_json_values_freeze_and_preserve_types_order_and_absence():
    payload = {"key": (True, 1, None)}
    call = ReferenceCall("pkg.f", (("x", (payload,)),))
    payload["key"] = (False,)
    assert call.args[0][1][0]["key"] == (True, 1, None)
    with pytest.raises(TypeError):
        call.args[0][1][0]["other"] = 1
    one = CallsReference(Subject("pkg.f"), (ReferenceCall("pkg.f", (("x", (True,)),)),))
    two = CallsReference(Subject("pkg.f"), (ReferenceCall("pkg.f", (("x", (1,)),)),))
    assert canonical_json(one) != canonical_json(two)
    assert canonical_json(ReferenceCall("pkg.f", ())) != canonical_json(
        ReferenceCall("pkg.f", (("x", (None,)),))
    )


def test_reject_bad_reference_and_tampered_identity():
    with pytest.raises(ValueError):
        ReferenceCall("pkg.f", (("x", (1,)), ("x", (2,))))
    with pytest.raises(ValueError):
        CallsReference(Subject("pkg.f"), ())
    with pytest.raises(ValueError):
        ReferenceCall("pkg.f", (("x", (float("nan"),)),))
    result = generate_l3(given())
    payload = json.loads(dumps(result))
    payload["items"][0]["operator"] = (
        "variation" if payload["items"][0]["operator"] == "copy" else "copy"
    )
    with pytest.raises(ValueError, match="identity"):
        loads(json.dumps(payload))


def test_reference_drops_positions_and_preserves_structured_literals():
    g = given("import pkg\npkg.connect({'key': [True, 1, None]})")
    result = generate_l3(g)
    assert result.items
    assert dumps(loads(dumps(result))) == dumps(result)
    g2 = given("\n\nimport pkg\n\npkg.connect({'key': [True, 1, None]})")
    assert {i.id for i in generate_l3(g2).items} == {i.id for i in result.items}


def test_nested_object_arguments_are_hashable_and_respect_equality():
    one = ReferenceCall("pkg.f", (("x", ({"a": (True, {"b": 0}), "c": None},)),))
    reordered = ReferenceCall("pkg.f", (("x", ({"c": None, "a": (1, {"b": 0.0})},)),))
    # Hashing follows the existing Python equality, including numeric equality.
    assert one == reordered and hash(one) == hash(reordered)
    assert len({one, reordered}) == 1
    result = generate_l3(given("import pkg\npkg.connect({'key': [True, {'nested': 1}]})"))
    restored = loads(dumps(result))
    assert set(result.items) == set(restored.items)
    assert {i.reference for i in result.items} == {i.reference for i in restored.items}


@pytest.mark.parametrize("operator", ["copy", "variation"])
def test_deduplicates_references_and_selects_source_deterministically(operator):
    g = given()
    extra = chunk_document(
        Document("other.md", "# Other\n```python\nimport pkg\npkg.connect('host')\n```"),
        project="pkg",
    )
    g = generation_input(g.inventory, (), (*g.chunks, *extra), "pkg", "snapshot")
    result = generate_l3(g)
    copies = [i for i in result.items if i.operator == operator]
    assert len(copies) == 1
    assert copies[0].source_example_id == min(e.id for e, _ in g.examples)
    assert any(
        s.question_kind == operator and s.reason == "duplicate-reference" for s in result.skipped
    )
    assert generate_l3(replace(g, examples=tuple(reversed(g.examples)))) == result
    frozen = replace(copies[0], wording=replace(copies[0].wording, writer="frozen-review"))
    assert frozen in generate_l3(replace(g, existing=(frozen,))).items


@pytest.mark.parametrize("operator", ["copy", "variation"])
def test_deduplication_preserves_json_types(operator):
    result = generate_l3(given("import pkg\npkg.connect(True)\npkg.connect(1)"))
    copies = [i for i in result.items if i.operator == operator]
    assert len(copies) == 2
    assert len({canonical_json(i.reference) for i in copies}) == 2


def test_sphinx_fixture_generates_l3_without_models():
    folder = Path(__file__).parents[1] / "fixtures/sphinx/xml-plain"
    xml = read_sphinx_xml(folder)
    chunks = tuple(c for d in xml.documents for c in chunk_blocks(d, project="fixturelib"))
    built = build_inventory(chunks)
    result = generate_l3(
        generation_input(built.inventory, built.conflicts, chunks, "fixturelib", "snapshot")
    )
    # This fixture's calls use unresolved/name-style snippets; do not broaden
    # the agreed exact/alias MVP rule merely to produce an item.
    assert result.items or result.skipped
    assert loads(dumps(result)) == result
