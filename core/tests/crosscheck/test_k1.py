"""K1 with hand-made docs: which call issues become findings, which are skipped, and their shape."""

from dataclasses import replace

from notinspec.chunking import Block, Chunk, Document, SignatureParameter, chunk_document
from notinspec.crosscheck import K1_VERSION, api_descriptions, check_calls_against_signatures
from notinspec.examples import example_call_records
from notinspec.findings import Finding
from notinspec.inventory import Change, Source, build_inventory

P = SignatureParameter


def _chunks(path: str, text: str) -> list[Chunk]:
    return chunk_document(Document(path, text), project="acme")


def _api(name: str, *blocks: Block) -> Chunk:
    chunk = _chunks(f"api/{name}.md", f"# {name}\n\nAPI text.\n")[0]
    return replace(chunk, blocks=chunk.blocks + blocks)


def _sig(name: str, objtype: str, *params: P) -> Block:
    return Block("signature", 1, 1, 1, name=name, objtype=f"py:{objtype}", parameters=params)


def _entry(name: str, type_: str | None = None) -> Block:
    return Block("field", 1, 1, 1, name=name, field="param", type=type_)


def _guide(code: str, heading: str = "Guide") -> list[Chunk]:
    return _chunks("guide.md", f"# {heading}\n\nUse the pool.\n\n```python\n{code}\n```\n")


POOL = _api(
    "Pool",
    _sig(
        "acme.Pool",
        "class",
        P("host"),
        P("port", default="80"),
        P("*"),
        P("timeout", default="None"),
    ),
    Block("signature", 1, 1, 1, name="acme.Pool.size", objtype="py:property"),
)
ZEN = _api(
    "zen",
    _sig("acme.zen", "function", P("func"), P("/"), P("pre_call")),
    _entry("func", "Callable, positional-only"),
    _entry("pre_call", "Optional[Callable]"),
    _entry("unpack_kwargs: bool, optional (default=False)"),
)
WRONG = """import acme
acme.Pool("h", retries=3)
acme.Pool("h", 80, 1)
acme.Pool("h", host="x")
acme.Pool()
acme.Pool("h", **options)
acme.Pool("h", port=1, timeout=2)
"""


def _call(finding: Finding) -> str | None:
    return next(e.quote for e in finding.evidence if e.kind == "call_record")


def _check(*chunks: Chunk, changes: tuple[Change, ...] = ()) -> tuple[Finding, ...]:
    inventory = build_inventory([c for c in chunks if c.source.startswith("api/")]).inventory
    if changes:
        inventory = replace(inventory, changes=changes)
    return check_calls_against_signatures(
        example_call_records(chunks, inventory), chunks, inventory
    )


def test_each_issue_of_a_wrong_call_is_a_finding() -> None:
    findings = _check(POOL, *_guide(WRONG))
    assert {(f.kind, _call(f)) for f in findings} == {
        ("unknown-parameter", 'acme.Pool("h", retries=3)'),
        ("too-many-positional", 'acme.Pool("h", 80, 1)'),
        ("multiple-values", 'acme.Pool("h", host="x")'),
        ("missing-required", "acme.Pool()"),
    }
    assert {f.check for f in findings} == {"K1"}
    assert {f.confidence for f in findings} == {"high"}
    assert {f.subject for f in findings} == {"acme.Pool"}
    assert {f.versions for f in findings} == {
        (("examples", "1"), ("k1", str(K1_VERSION)), ("python_adapter", "2"))
    }


def test_evidence_is_the_call_and_the_signature() -> None:
    guide = _guide(WRONG)
    findings = _check(POOL, *guide)
    finding = next(f for f in findings if f.kind == "unknown-parameter")
    call, signature = sorted(finding.evidence, key=lambda e: e.kind)
    assert (call.kind, call.section_id, call.chunk_id) == (
        "call_record",
        guide[0].section_id,
        guide[0].id,
    )
    assert call.text == call.quote == 'acme.Pool("h", retries=3)'
    assert signature.kind == "signature" and signature.ref == "acme.Pool#0"
    assert (signature.section_id, signature.chunk_id) == (POOL.section_id, POOL.id)
    assert signature.quote == "acme.Pool(host, port=80, *, timeout=None)"
    assert finding.message == (
        "acme.Pool: the example passes `retries`, which the signature "
        "`acme.Pool(host, port=80, *, timeout=None)` has no parameter for"
    )


def test_two_unknown_keywords_of_one_call_are_one_finding() -> None:
    (finding,) = _check(POOL, *_guide('import acme\nacme.Pool("h", a=1, b=2)'))
    assert "`a`, `b`" in finding.message


def test_the_same_call_twice_in_a_section_is_one_finding_and_order_does_not_matter() -> None:
    code = 'import acme\nacme.Pool("h", retries=3)\n'
    chunks = _chunks(
        "guide.md", f"# Guide\n\n```python\n{code}```\n\nAgain:\n\n```python\n{code}```\n"
    )
    (finding,) = _check(POOL, *chunks)
    assert _check(*reversed([POOL, *chunks])) == (finding,)


def test_calls_that_fit_unpacked_and_unresolved_calls_give_nothing() -> None:
    code = """import acme
import requests
acme.Pool("h", port=1, timeout=2)
acme.Pool("h", **options)
acme.Missing(x=1)
requests.get("x", nope=1)
"""
    assert _check(POOL, *_guide(code)) == ()


def test_wrong_module_and_not_callable_give_nothing() -> None:
    """networkx: `nx.community.louvain_communities` is re-exported, `G.edges(data=True)` calls a
    property whose value is callable."""
    code = 'import acme\nacme.sub.Pool("h")\np = acme.Pool("h")\np.size(1)\n'
    guide = _guide(code)
    inventory = build_inventory([POOL]).inventory
    ((_, records),) = example_call_records(guide, inventory)
    assert {i.kind for c in records.calls for i in c.issues} == {"wrong-module", "not-callable"}
    assert _check(POOL, *guide) == ()


def test_examples_in_a_changelog_are_history() -> None:
    changelog = _chunks(
        "changes.md", f"# Changelog\n\n## 2.0.0 (2023-04-26)\n\nOld:\n\n```python\n{WRONG}```\n"
    )
    assert "2.0.0" in changelog[-1].breadcrumb
    assert _check(POOL, *changelog) == ()


def test_what_the_parameter_entries_document_is_not_reported() -> None:
    """hydra-zen: `zen(func, /, pre_call, ZenWrapper)` without defaults, `unpack_kwargs` only in
    the entries. The line is incomplete; the example is right."""
    code = "import acme\nacme.zen(f, unpack_kwargs=True)\nacme.zen(pre_call=g)\n"
    (finding,) = _check(ZEN, *_guide(code))
    # `func` is required by the line and by its entry: still a finding
    assert (finding.kind, _call(finding)) == ("missing-required", "acme.zen(pre_call=g)")
    assert "`func`" in finding.message


def test_parameter_entries_belong_to_the_signature_before_them() -> None:
    chunk = _api(
        "Box",
        _sig("acme.Box", "class", P("width")),
        _entry("width", "int"),
        _sig("acme.Box.grow", "method", P("by")),
        Block("signature", 1, 1, 1, field="return-type", type="Box"),  # still the same lines
        _sig("acme.Box.shrink", "method", P("by")),
        _entry("by, step", "int, optional"),
    )
    descriptions = api_descriptions([chunk])
    assert set(descriptions["acme.Box"].entries) == {"width"}
    assert set(descriptions["acme.Box.grow"].entries) == {"by", "step"}
    assert descriptions["acme.Box.shrink"].entries == descriptions["acme.Box.grow"].entries
    assert descriptions["acme.Box"].chunk == chunk


def test_a_removed_parameter_is_left_to_k4() -> None:
    removed = Change(
        "acme.Pool", "removed", "2.0", (Source("signature", POOL.section_id),), "retries"
    )
    findings = _check(POOL, *_guide(WRONG), changes=(removed,))
    assert "unknown-parameter" not in {f.kind for f in findings}
    assert len(findings) == 3
