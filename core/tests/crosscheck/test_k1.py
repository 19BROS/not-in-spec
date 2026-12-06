"""K1 with hand-made docs: which call issues become findings, which are skipped, and their shape."""

from dataclasses import replace

import pytest

from notinspec.adapters.python import PYTHON_ADAPTER_VERSION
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
    _sig("acme.zen", "function", P("func"), P("/"), P("pre_call"), P("exclude", default="None")),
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
        (
            ("examples", "1"),
            ("k1", str(K1_VERSION)),
            ("python_adapter", str(PYTHON_ADAPTER_VERSION)),
        )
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
    property whose value is callable. A call from the wrong module may mean another symbol of
    that name (Django's `messages.debug` is not `context_processors.debug`): none of its
    issues is reported."""
    code = 'import acme\nacme.sub.Pool()\np = acme.Pool("h")\np.size(1)\n'
    guide = _guide(code)
    inventory = build_inventory([POOL]).inventory
    ((_, records),) = example_call_records(guide, inventory)
    assert {i.kind for c in records.calls for i in c.issues} == {
        "wrong-module",
        "missing-required",
        "not-callable",
    }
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


# review of #163: when K1 has nothing to report


def _api_page(name: str, code: str, *blocks: Block) -> Chunk:
    """An API page whose description has an example of its own."""
    chunk = _chunks(f"api/{name}.md", f"# {name}\n\nAPI text.\n\n```python\n{code}\n```\n")[0]
    return replace(chunk, blocks=chunk.blocks + blocks)


def test_a_signature_line_shorter_than_its_entries_is_not_trusted() -> None:
    """`.. py:function:: warn` (no parentheses) or a C function autodoc cannot read shows `()`;
    hydra-zen's `zen(func, /, pre_call, ZenWrapper)` leaves out 5 of its 8 entries."""
    short = _api("warn", _sig("acme.warn", "function"), _entry("prefix", "str"))
    assert _check(short, *_guide('import acme\nacme.warn("p:")')) == ()
    # without entries the line is all the docs say: Sphinx's `prefixed_warnings()` called with
    # an argument stays a `high` finding
    bare = _api("warn", _sig("acme.warn", "function"))
    (finding,) = _check(bare, *_guide('import acme\nacme.warn("p:")'))
    assert (finding.kind, finding.confidence) == ("too-many-positional", "high")


@pytest.mark.parametrize(
    "heading",
    [
        "2.0.0 (2023-04-26)",
        "v1.2",
        "Release 7.3.0 (released Apr 14, 2024)",
        "Version 2.0",
        "1.0.0 - 2024-01-01",
        "[1.0.0] - 2024-01-01",
    ],
)
def test_examples_under_a_version_heading_are_history(heading: str) -> None:
    chunks = _chunks("news.md", f"# News\n\n## {heading}\n\nOld:\n\n```python\n{WRONG}```\n")
    assert _check(POOL, *chunks) == ()


@pytest.mark.parametrize(
    "title",
    [
        "Changelog",
        "0.4 Changelog",
        "Changes 2.6.1",
        "Release history",
        "Release notes",
        "Django 1.10 release notes",
        "What's New in Acme 2.0?",
        "What’s New in Acme 2.0?",
        "Migration guide from 1.X to 2.0",
        "Migrating to Acme 2",
        "How to upgrade Acme to a newer version",
        "Upgrading",
        "Porting your apps from Acme 0.96 to 1.0",
        "Deprecations and Removals",
        "Deprecated APIs",
        "History",
    ],
)
def test_examples_on_a_history_page_are_history(title: str) -> None:
    chunks = _chunks("page.md", f"# {title}\n\n## Retries\n\nOld:\n\n```python\n{WRONG}```\n")
    assert _check(POOL, *chunks) == ()


@pytest.mark.parametrize(
    "title", ["Migrations", "Migration operations", "Release process", "Python 3.12 support"]
)
def test_other_pages_are_checked(title: str) -> None:
    """Django's "Migrations" pages are about database migrations, current code."""
    chunks = _chunks("page.md", f"# {title}\n\n```python\n{WRONG}```\n")
    assert len(_check(POOL, *chunks)) == 4


def test_a_call_a_session_shows_failing_is_on_purpose() -> None:
    session = """>>> import acme
>>> acme.Pool("h", retries=3)
Traceback (most recent call last):
  ...
TypeError: unexpected keyword argument 'retries'
>>> acme.Pool("h", 80, 1)
"""
    chunks = _chunks("guide.md", f"# Guide\n\n```pycon\n{session}```\n")
    (finding,) = _check(POOL, *chunks)
    assert (finding.kind, _call(finding)) == ("too-many-positional", '>>> acme.Pool("h", 80, 1)')


def test_a_signature_the_reader_could_not_split_is_not_trusted() -> None:
    """SQLAlchemy's `checkfirst: Union[bool, CheckFirst]=<CheckFirst.ALL: 62>` became two
    parameters, `checkfirst` (required) and `CheckFirst]`; pytest's `warns` has a garbled overload
    next to a good one, so which one the call meant is unknown."""
    table = _api(
        "Table",
        _sig("acme.Table", "class"),
        _sig("acme.Table.create", "method", P("bind"), P("checkfirst"), P("CheckFirst]")),
        _sig("acme.warns", "function", P("expected, *, match: str = <class 'Warning'>")),
        _sig("acme.warns", "function", P("expected"), P("func")),
    )
    code = "import acme\nacme.Table().create(engine)\nacme.warns(UserWarning, match='x')\n"
    assert _check(table, *_guide(code)) == ()


def test_base_classes_in_a_class_signature_are_not_parameters() -> None:
    """Django: `.. class:: Atom1Feed(SyndicationFeed)`."""
    feed = _api(
        "feed",
        _sig("acme.Feed", "class", P("title")),
        _sig("acme.AtomFeed", "class", P("Feed")),
    )
    code = 'import acme\nacme.AtomFeed(title="x")\nacme.Feed()\n'
    (finding,) = _check(feed, *_guide(code))
    assert (finding.subject, finding.kind) == ("acme.Feed", "missing-required")


def test_a_bare_name_counts_only_on_the_symbols_own_page() -> None:
    """A name the example never imports is a guess elsewhere (Django's coding style page calls
    a placeholder `get_user()`), and a builtin's name is never the symbol (`set()`)."""
    get_user = _sig("acme.get_user", "function", P("request"))
    fits = _sig("acme.set", "function", P("key"), P("value"))
    elsewhere = _guide('f"hello {get_user()}"\ntitles = set()')
    assert _check(_api("auth", get_user, fits), *elsewhere) == ()
    # on its own page the name is the symbol, unless it is a builtin
    own = _api_page("auth", "get_user()\ntitles = set()", get_user, fits)
    (finding,) = _check(own)
    assert (finding.subject, finding.kind) == ("acme.get_user", "missing-required")
    # a package name is an import (`pytest.mark.filterwarnings(…)` without `import pytest`)
    (finding,) = _check(_api("auth", get_user), *_guide("acme.get_user()"))
    assert finding.subject == "acme.get_user"


def test_a_method_called_through_its_class_takes_the_instance_first() -> None:
    """click's "Command Aliases": `click.Group.get_command(self, ctx, matches[0])`."""
    group = _api(
        "Group",
        _sig("acme.Group", "class"),
        _sig("acme.Group.get_command", "method", P("ctx"), P("cmd_name")),
    )
    code = (
        "import acme\n"
        "class Aliased(acme.Group):\n"
        "    def get_command(self, ctx, cmd_name):\n"
        "        return acme.Group.get_command(self, ctx, cmd_name)\n"
        "acme.Group().get_command(ctx, 'a', 'b')\n"
    )
    (finding,) = _check(group, *_guide(code))
    assert (finding.kind, _call(finding)) == (
        "too-many-positional",
        "acme.Group().get_command(ctx, 'a', 'b')",
    )


def test_an_alias_without_a_parameter_list_is_not_trusted() -> None:
    """attrs: `.. function:: attr.fields_dict` with "Same as `attrs.fields_dict`." shows
    `attr.fields_dict()`; a function that really takes nothing is still checked."""
    new = _api("new", _sig("acme.fields", "function", P("cls")))
    old = replace(
        _api("old", _sig("acme.old.fields", "function"), _sig("acme.old.reset", "function")),
        text="# old\n\nSame as `acme.fields`.\n",
    )
    code = "import acme\nacme.old.fields(C)\nacme.old.reset(C)\n"
    (finding,) = _check(new, old, *_guide(code))
    assert (finding.subject, finding.kind) == ("acme.old.reset", "too-many-positional")
