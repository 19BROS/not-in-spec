from dataclasses import replace

from notinspec.adapters.canonical import canonical_json
from notinspec.chunking import Document, chunk_document
from notinspec.examples import example_call_records
from notinspec.inventory import Conflict, Inventory, Parameter, Signature, Source, Symbol
from notinspec.tasks.profile import build_l3_profiles
from notinspec.tasks.values import select_parameter_value

SOURCES = (Source("signature", "api"),)


def symbol(required=True, sources=SOURCES):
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
    return Symbol("pkg.connect", "function", sources, (Signature(ps, sources),))


def examples(inventory, code):
    chunks = chunk_document(
        Document("guide.md", f"# Guide\n```python\nimport pkg\n{code}\n```"), project="pkg"
    )
    return example_call_records(chunks, inventory)


def test_required_parameters_need_clean_base():
    inv = Inventory((symbol(),))
    p = build_l3_profiles(inv, ())[0]
    assert p.copy.state == p.variation.state == "unavailable"
    p = build_l3_profiles(inv, examples(inv, "pkg.connect('localhost')"))[0]
    assert p.copy.state == p.variation.state == "candidate"
    assert p.variation_parameters[0].base == p.copy_calls[0]
    assert p.used_parameters == ("host",)


def test_no_required_signature_can_supply_own_base():
    p = build_l3_profiles(Inventory((symbol(False),)), ())[0]
    assert p.variation.state == "candidate"
    assert p.variation_parameters[0].base is None


def test_bad_calls_and_used_parameters():
    inv = Inventory((symbol(),))
    for code in (
        "pkg.connect()",
        "pkg.connect(value)",
        "pkg.connect(*xs)",
        "pkg.connect('x', wrong=1)",
    ):
        assert build_l3_profiles(inv, examples(inv, code))[0].copy.state == "unavailable"
    p = build_l3_profiles(inv, examples(inv, "pkg.connect('x', enabled=False)"))[0]
    assert p.copy.state == "candidate" and p.variation.state == "unavailable"


def test_conflicts_weak_and_noncallable():
    inv = Inventory((symbol(False),))
    c = Conflict("pkg.connect(enabled)", "default", "True", "False", SOURCES)
    p = build_l3_profiles(inv, (), conflicts=(c,))[0]
    assert p.copy.state == p.variation.state == "review-required"
    p = build_l3_profiles(Inventory((replace(symbol(False), kind="attribute"),)), ())[0]
    assert p.copy.reason == p.variation.reason == "not-callable"
    weak = Inventory((symbol(False, (Source("example", "guide"),)),))
    assert build_l3_profiles(weak, ())[0].variation.state == "review-required"


def test_empty_and_deterministic():
    assert build_l3_profiles(Inventory(()), ()) == ()
    inv = Inventory((symbol(),))
    ex = examples(inv, "pkg.connect('x')\npkg.connect('y')")
    assert canonical_json(build_l3_profiles(inv, ex)) == canonical_json(
        build_l3_profiles(inv, tuple(reversed(ex)))
    )


def test_bool_flip_and_literal_restriction():
    p = symbol().signatures[0].parameters[1]
    assert select_parameter_value(p).value.literal is False
    assert select_parameter_value(replace(p, type="Literal[True]")).value is None
    assert select_parameter_value(replace(p, type=None)).reason == "only-default-value"
