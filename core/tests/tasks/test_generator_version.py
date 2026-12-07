"""A generator metadata bump must not invalidate references or frozen item identities."""

from dataclasses import replace

import pytest

from notinspec.chunking import Document, chunk_document
from notinspec.inventory import Inventory, Parameter, Signature, Source, Symbol
from notinspec.pipeline import generation_input
from notinspec.tasks import generate_l0, generate_l1
from notinspec.tasks.l3 import generate_l3


def given():
    chunks = chunk_document(
        Document("guide.md", "# API\n```python\nimport pkg\npkg.connect(timeout=30)\n```"),
        project="pkg",
    )
    sources = (Source("signature", chunks[0].section_id),)
    parameters = (
        Parameter("timeout", "keyword_only", False, sources, type="int", default="10"),
        Parameter("enabled", "keyword_only", False, sources, type="bool", default="True"),
    )
    symbol = Symbol("pkg.connect", "function", sources, (Signature(parameters, sources),))
    return generation_input(Inventory((symbol,)), (), chunks, "pkg", "snapshot")


def generate(level, g):
    if level == "L3":
        return generate_l3(g)
    return {"L0": generate_l0, "L1": generate_l1}[level](
        g.inventory, context=g.context, chunks=g.chunks, conflicts=g.conflicts, existing=g.existing
    )


@pytest.mark.parametrize("level", ["L0", "L1", "L3"])
def test_generator_version_five_changes_only_new_item_metadata(level):
    g = given()
    assert g.context.generator_version == 5
    # Exercise the current generator with old metadata to verify identity
    # compatibility, not to simulate an older implementation's output set.
    old = generate(level, replace(g, context=replace(g.context, generator_version=4)))
    current = generate(level, g)
    assert current.items and {i.generator_version for i in current.items} == {5}
    assert current.skipped == old.skipped
    assert tuple(replace(i, generator_version=4) for i in current.items) == old.items
    assert [i.id for i in current.items] == [i.id for i in old.items]
    if level == "L3":
        assert {i.operator for i in current.items} == {"copy", "variation", "adaptation"}


def test_version_four_copy_variation_stay_frozen_while_new_adaptation_records_five():
    g = given()
    old = generate_l3(replace(g, context=replace(g.context, generator_version=4)))
    frozen = tuple(
        replace(i, wording=replace(i.wording, writer="frozen-v4"))
        for i in old.items
        if i.operator in ("copy", "variation")
    )
    result = generate_l3(replace(g, existing=frozen))
    assert frozen and all(any(item is prior for item in result.items) for prior in frozen)
    new = [i for i in result.items if i.operator == "adaptation"]
    assert new and all(i.generator_version == 5 for i in new)
