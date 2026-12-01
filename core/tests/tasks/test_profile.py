from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from notinspec.adapters.canonical import canonical_json
from notinspec.adapters.python import ApiIndex, normalize_calls, parse_python
from notinspec.chunking import chunk_blocks
from notinspec.examples import ExampleCallRecords, extract_examples, normalize_example, read_calls
from notinspec.inventory import (
    Conflict,
    Inventory,
    Parameter,
    Signature,
    Source,
    Symbol,
    build_inventory,
)
from notinspec.sphinx import read_sphinx_xml
from notinspec.tasks.profile import VariationParameter, build_l3_profiles

SOURCES = (Source("signature", "api"),)
WEAK = (Source("example", "guide"),)


def symbol(path="pkg.connect", sources=SOURCES):
    parameters = (
        Parameter("host", "positional_or_keyword", True, sources),
        Parameter("timeout", "keyword_only", False, sources, default="10"),
        Parameter("kwargs", "var_keyword", False, sources),
    )
    return Symbol(path, "function", sources, (Signature(parameters, sources),))


def records(inventory, code, eid="example"):
    parsed = parse_python(code, "python")
    normalized = normalize_calls(parsed.calls, ApiIndex(inventory))
    return ExampleCallRecords(eid, normalized.calls, normalized.unresolved, ())


def test_signature_without_examples_can_supply_variation_but_not_copy():
    (profile,) = build_l3_profiles(Inventory((symbol(),)), ())
    assert profile.copy.reason == "no-verified-example-call"
    assert profile.copy.state == "unavailable"
    assert profile.variation.state == "candidate"
    assert profile.variation_parameters == (
        VariationParameter(0, "host"),
        VariationParameter(0, "timeout"),
    )
    with pytest.raises(FrozenInstanceError):
        profile.symbol = "changed"


def test_parsing_is_not_verification_and_positional_usage_is_counted():
    inventory = Inventory((symbol(),))
    calls = records(inventory, "pkg.connect('localhost')")
    (profile,) = build_l3_profiles(inventory, (calls,))
    assert profile.copy.state == "unavailable"
    assert profile.example_ids == ("example",)
    assert profile.used_parameters == ("host",)
    assert profile.variation_parameters == (VariationParameter(0, "timeout"),)
    (verified,) = build_l3_profiles(inventory, (calls,), verified_example_ids=("example",))
    assert verified.copy.state == "candidate"
    assert [(c.example_id, c.call_index) for c in verified.copy_calls] == [("example", 0)]


def test_invalid_example_usage_still_excludes_variation():
    inventory = Inventory((symbol(),))
    calls = records(inventory, "pkg.connect(timeout=1)")  # missing required host
    (profile,) = build_l3_profiles(inventory, (calls,), verified_example_ids=("example",))
    assert profile.copy.state == "unavailable"
    assert profile.used_parameters == ("timeout",)
    assert profile.variation_parameters == (VariationParameter(0, "host"),)


def test_weak_signature_requires_review_even_with_verified_example():
    inventory = Inventory((symbol(sources=WEAK),))
    calls = records(inventory, "pkg.connect('localhost')")
    (profile,) = build_l3_profiles(inventory, (calls,), verified_example_ids=("example",))
    assert profile.copy.state == "candidate"
    assert profile.variation.state == "review-required"
    assert profile.variation.reason == "no-reliable-signature"
    assert profile.signature_indices == profile.variation_parameters == ()


def test_missing_inputs_and_non_callable_symbols_have_reasons():
    assert build_l3_profiles(Inventory(()), ()) == ()
    inventory = Inventory((Symbol("pkg.bare", "function", SOURCES),))
    (bare,) = build_l3_profiles(inventory, ())
    assert bare.copy.state == bare.variation.state == "unavailable"
    assert bare.variation.reason == "no-reliable-signature"
    (attribute,) = build_l3_profiles(Inventory((replace(symbol(), kind="attribute"),)), ())
    assert attribute.copy.reason == attribute.variation.reason == "not-callable"
    assert attribute.variation_parameters == attribute.copy_calls == ()


def test_all_parameters_used_and_weak_parameter_sources():
    inventory = Inventory((symbol(),))
    calls = records(inventory, "pkg.connect('localhost', timeout=1)")
    (profile,) = build_l3_profiles(inventory, (calls,))
    assert profile.variation.reason == "no-unused-documented-parameter"
    strong = symbol()
    signature = replace(
        strong.signatures[0], parameters=symbol(sources=WEAK).signatures[0].parameters
    )
    (mixed,) = build_l3_profiles(Inventory((replace(strong, signatures=(signature,)),)), ())
    assert mixed.variation.state == "unavailable"


def test_conflict_blocks_candidates_without_blocking_unrelated_symbol():
    unrelated = symbol("pkg.other", sources=(Source("signature", "other-api"),))
    inventory = Inventory((symbol(), unrelated))
    conflict = Conflict("pkg.connect(timeout)", "default", "10", "20", SOURCES)
    calls = records(inventory, "pkg.connect('localhost')")
    first, other = build_l3_profiles(
        inventory, (calls,), verified_example_ids=("example",), conflicts=(conflict,)
    )
    assert first.copy.state == first.variation.state == "review-required"
    assert first.copy.reason == "conflicting-inventory"
    assert first.copy_calls == first.variation_parameters == ()
    assert other.variation.state == "candidate"


def test_profiles_are_deterministic_and_usage_is_per_symbol():
    inventory = Inventory((symbol(), symbol("pkg.other")))
    one = records(inventory, "pkg.connect('localhost', timeout=1)", "one")
    two = records(inventory, "pkg.other('localhost')", "two")
    forward = build_l3_profiles(inventory, (one, two), verified_example_ids=("one", "two"))
    reverse = build_l3_profiles(inventory, (two, one, one), verified_example_ids=("two", "one"))
    assert canonical_json(forward) == canonical_json(reverse)
    assert forward[0].variation.state == "unavailable"
    assert forward[1].variation_parameters == (VariationParameter(0, "timeout"),)


def test_inconsistent_verification_inputs_fail_explicitly():
    inventory = Inventory((symbol(),))
    one = records(inventory, "pkg.connect('one')")
    two = records(inventory, "pkg.connect('two')")
    with pytest.raises(ValueError, match="different call records"):
        build_l3_profiles(inventory, (one, two))
    with pytest.raises(ValueError, match="verified example is missing"):
        build_l3_profiles(inventory, (), verified_example_ids=("missing",))


def test_sphinx_fixture_uses_existing_reader_and_call_normalizer():
    folder = Path(__file__).parents[1] / "fixtures" / "sphinx" / "xml-plain"
    xml = read_sphinx_xml(folder)
    chunks = tuple(c for d in xml.documents for c in chunk_blocks(d, project="fixturelib"))
    built = build_inventory(chunks)
    index = ApiIndex(built.inventory)
    calls = []
    for example in extract_examples(chunks):
        raw = read_calls(example)
        if raw is not None:
            calls.append(normalize_example(example, raw, index))
    profiles = build_l3_profiles(built.inventory, calls, conflicts=built.conflicts)
    assert len(profiles) == len(built.inventory.symbols)
    assert any(p.example_ids for p in profiles)
    assert any(p.variation.state == "candidate" for p in profiles)
    assert all(p.copy.state != "candidate" for p in profiles)  # no verification supplied
