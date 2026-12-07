"""L3 references must not require API retired at the snapshot version (issue #183)."""

from dataclasses import replace
from pathlib import Path

import pytest

from notinspec.chunking import Document, chunk_blocks, chunk_document
from notinspec.inventory import (
    Change,
    Constraint,
    Inventory,
    Parameter,
    Signature,
    Source,
    Symbol,
    build_inventory,
)
from notinspec.pipeline import generation_input
from notinspec.sphinx import read_sphinx_xml
from notinspec.tasks import GenerationResult, dumps, loads
from notinspec.tasks.l3 import generate_l3


def given(symbol="pkg.connect", *, required=True, code=None):
    code = code or f"import pkg\n{symbol}('example.org', timeout=30)"
    chunks = chunk_document(Document("guide.md", f"# API\n```python\n{code}\n```"), project="pkg")
    sources = (Source("signature", chunks[0].section_id),)
    parameters = (
        Parameter("host", "positional_or_keyword", required, sources, type="str"),
        Parameter(
            "timeout",
            "keyword_only",
            False,
            sources,
            type="int",
            default="10",
            constraints=(Constraint("range", sources, minimum="0", maximum="120"),),
        ),
        Parameter("enabled", "keyword_only", False, sources, type="bool", default="True"),
    )
    target = Symbol(symbol, "function", sources, (Signature(parameters, sources),))
    g = generation_input(Inventory((target,)), (), chunks, "pkg", "snapshot")
    return replace(g, context=replace(g.context, docs_version="0.9.0"))


def with_changes(g, *changes):
    return replace(g, inventory=replace(g.inventory, changes=changes))


def change(symbol="pkg.connect", kind="deprecated", version="0.9.0", parameter=None):
    return Change(symbol, kind, version, (Source("signature", "api"),), parameter=parameter)


@pytest.mark.parametrize("kind", ["deprecated", "removed"])
@pytest.mark.parametrize("parameter", [None, "host", "timeout"])
def test_retired_symbol_or_supplied_parameter_blocks_every_operator(kind, parameter):
    g = given()
    assert {i.operator for i in generate_l3(g).items} == {"copy", "adaptation", "variation"}
    result = generate_l3(with_changes(g, change(kind=kind, parameter=parameter)))
    assert not result.items
    assert {s.question_kind for s in result.skipped if s.reason == f"{kind}-api"} == {
        "copy",
        "adaptation",
        "variation",
    }


@pytest.mark.parametrize("kind", ["deprecated", "removed"])
def test_unused_parameter_does_not_block_copy_or_adaptation(kind):
    result = generate_l3(with_changes(given(), change(kind=kind, parameter="enabled")))
    assert {i.operator for i in result.items} == {"copy", "adaptation"}
    assert any(s.question_kind == "variation" and s.reason == f"{kind}-api" for s in result.skipped)


def test_signature_only_variation_filters_the_added_parameter():
    g = given(required=False, code="pass")
    before = generate_l3(g)
    assert {name for i in before.items for name, _ in i.reference.calls[0].args} == {
        "timeout",
        "enabled",
    }
    result = generate_l3(with_changes(g, change(parameter="enabled")))
    assert len(result.items) == 1
    assert result.items[0].reference.calls[0].args == (("timeout", (0,)),)


@pytest.mark.parametrize(
    ("docs_version", "api_version", "blocked"),
    [
        ("0.8.9", None, False),
        ("0.9.0rc1", None, False),
        ("0.9.0", None, True),
        ("1.0", None, True),
        ("latest", None, True),
        ("latest", "0.8", False),
        ("0.8", "1.0", True),
    ],
)
def test_change_uses_effective_api_version(docs_version, api_version, blocked):
    g = with_changes(given(), change())
    g = replace(g, context=replace(g.context, docs_version=docs_version, api_version=api_version))
    assert bool(generate_l3(g).items) is not blocked


@pytest.mark.parametrize("parameter", [None, "timeout"])
def test_readdition_restores_generation_and_change_order_is_irrelevant(parameter):
    g = with_changes(
        given(),
        change(kind="removed", version="0.8", parameter=parameter),
        change(kind="added", parameter=parameter),
    )
    assert generate_l3(g).items
    assert generate_l3(g) == generate_l3(
        replace(g, inventory=replace(g.inventory, changes=tuple(reversed(g.inventory.changes))))
    )
    earlier = replace(g, context=replace(g.context, docs_version="0.8.5"))
    assert not generate_l3(earlier).items


def test_invalid_change_versions_and_other_names_do_not_block():
    g = given()
    assert generate_l3(
        with_changes(g, change(version="next"), change("pkg.other"), change(parameter="other"))
    ) == generate_l3(g)


@pytest.mark.parametrize("kind", ["deprecated", "removed"])
@pytest.mark.parametrize("has_parent", [True, False])
def test_retired_enclosing_class_blocks_its_methods_but_not_similar_prefixes(kind, has_parent):
    g = given("pkg.Client.connect")
    method = replace(g.inventory.symbols[0], kind="staticmethod")
    parent = Symbol("pkg.Client", "class", method.sources)
    g = replace(g, inventory=Inventory((method, parent) if has_parent else (method,)))
    assert generate_l3(g).items
    assert not generate_l3(with_changes(g, change("pkg.Client", kind=kind))).items
    assert generate_l3(with_changes(g, change("pkg.Clien", kind=kind))).items
    assert generate_l3(with_changes(g, change("pkg.Client", kind=kind, parameter="timeout"))).items


def test_newly_retired_api_is_filtered_before_frozen_reuse():
    g = given()
    frozen = generate_l3(g).items
    assert generate_l3(replace(g, existing=frozen)).items == frozen
    assert not generate_l3(replace(with_changes(g, change()), existing=frozen)).items


def test_operator_bump_preserves_legacy_exports_but_does_not_reuse_old_ids():
    g = given()
    fresh = generate_l3(g)
    assert {i.operator_version for i in fresh.items} == {2}
    legacy = tuple(replace(i, operator_version=1) for i in fresh.items)
    assert set(loads(dumps(GenerationResult(legacy, ()))).items) == set(legacy)
    assert not {i.id for i in legacy} & {
        i.id for i in generate_l3(replace(g, existing=legacy)).items
    }


def test_hydra_zen_frozen_regression_from_built_xml():
    folder = Path(__file__).parents[3] / "core/examples/sphinx/hydra-zen/xml"
    xml = read_sphinx_xml(folder)
    chunks = tuple(c for d in xml.documents for c in chunk_blocks(d, project="hydra-zen"))
    built = build_inventory(chunks)
    assert any(
        c.symbol == "hydra_zen.make_custom_builds_fn"
        and c.parameter == "frozen"
        and c.kind == "deprecated"
        and c.version == "0.9.0"
        for c in built.inventory.changes
    )
    g = generation_input(built.inventory, built.conflicts, chunks, "hydra-zen", "snapshot")
    historical = generate_l3(replace(g, context=replace(g.context, docs_version="0.8.9")))
    current = generate_l3(replace(g, context=replace(g.context, docs_version="0.9.0")))

    def requires_frozen(item):
        return any(
            c.symbol == "hydra_zen.make_custom_builds_fn" and "frozen" in dict(c.args)
            for c in item.reference.calls
        )

    assert any(requires_frozen(i) for i in historical.items)
    assert current.items and not any(requires_frozen(i) for i in current.items)
    assert any(s.reason == "deprecated-api" for s in current.skipped)
