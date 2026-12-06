"""K4 with hand-made docs: removed names in example calls, old code on purpose, confidence."""

from dataclasses import replace

import pytest

from notinspec.adapters.python import PYTHON_ADAPTER_VERSION
from notinspec.chunking import Block, Chunk, Document, SignatureParameter, chunk_document
from notinspec.crosscheck import K4_VERSION, check_calls_against_changes
from notinspec.examples import example_call_records
from notinspec.findings import Finding
from notinspec.inventory import Change, ChangeKind, Source, build_inventory

P = SignatureParameter


def _chunks(path: str, text: str) -> list[Chunk]:
    return chunk_document(Document(path, text), project="acme")


RETRY = _chunks("api/retry.md", "# Retry\n\nAPI text.\n")[0]
RETRY = replace(
    RETRY,
    blocks=RETRY.blocks
    + (
        Block(
            "signature",
            1,
            1,
            1,
            name="acme.Retry",
            objtype="py:class",
            parameters=(P("total", default="10"), P("allowed_methods", default="None")),
        ),
    ),
)
CHANGELOG = _chunks(
    "changes.md", "# Changelog\n\n## 2.0.0 (2023-04-26)\n\n- Removed `Retry(method_whitelist)`.\n"
)[-1]
OLD_CALLS = """import acme
acme.Retry(method_whitelist={"GET"})
acme.contrib.appengine.AppEngineManager(1)
"""


def _guide(code: str = OLD_CALLS, prose: str = "Retries are configurable.") -> list[Chunk]:
    return _chunks("guide.md", f"# Guide\n\n{prose}\n\n```python\n{code}```\n")


def _change(
    symbol: str,
    parameter: str | None = None,
    kind: ChangeKind = "removed",
    version: str = "2.0.0",
    source: Source | None = None,
    replacement: str | None = None,
) -> Change:
    source = source or Source("changelog", CHANGELOG.section_id)
    return Change(symbol, kind, version, (source,), parameter, replacement)


REMOVED = (
    _change("acme.Retry", "method_whitelist", replacement="allowed_methods"),
    _change("acme.contrib.appengine"),
)


def _check(
    *chunks: Chunk, changes: tuple[Change, ...] = REMOVED, docs_version: str | None = None
) -> tuple[Finding, ...]:
    inventory = build_inventory([RETRY]).inventory
    return check_calls_against_changes(
        example_call_records(chunks, inventory),
        chunks,
        inventory,
        changes=changes,
        docs_version=docs_version,
    )


def _call(finding: Finding) -> str | None:
    return next(e.quote for e in finding.evidence if e.kind == "call_record")


def test_removed_parameter_and_symbol_in_a_guide() -> None:
    guide = _guide()
    parameter, symbol = sorted(_check(RETRY, CHANGELOG, *guide), key=lambda f: f.kind)
    assert (parameter.check, parameter.kind, parameter.subject) == (
        "K4",
        "removed-parameter",
        "acme.Retry",
    )
    assert _call(parameter) == 'acme.Retry(method_whitelist={"GET"})'
    assert parameter.message == (
        "acme.Retry: the example passes `method_whitelist`, removed in 2.0.0; "
        "use `allowed_methods` instead"
    )
    (change,) = [e for e in parameter.evidence if e.kind == "change"]
    assert (change.ref, change.section_id) == (
        "acme.Retry(method_whitelist) removed 2.0.0",
        CHANGELOG.section_id,
    )
    assert (symbol.kind, symbol.subject) == ("removed-symbol", "acme.contrib.appengine")
    assert _call(symbol) == "acme.contrib.appengine.AppEngineManager(1)"
    assert symbol.message == (
        "acme.contrib.appengine: the example calls `acme.contrib.appengine.AppEngineManager`, "
        "removed in 2.0.0"
    )
    assert {f.versions for f in (parameter, symbol)} == {
        (
            ("examples", "1"),
            ("k4", str(K4_VERSION)),
            ("python_adapter", str(PYTHON_ADAPTER_VERSION)),
        )
    }


def test_confidence_is_high_only_beyond_the_changelog() -> None:
    """A `Change` only from a *change* claim waits for review (SPEC §6.3)."""
    assert {f.confidence for f in _check(RETRY, *_guide())} == {"low"}
    directive = Source("signature", RETRY.section_id)
    changes = tuple(replace(c, sources=(*c.sources, directive)) for c in REMOVED)
    assert {f.confidence for f in _check(RETRY, *_guide(), changes=changes)} == {"high"}


def test_old_code_on_purpose_gives_nothing() -> None:
    # the section's prose names the removed name: a migration guide's "before"
    migration = _guide(prose="`method_whitelist` and `appengine` were removed in 2.0.")
    assert _check(RETRY, *migration) == ()
    # an example under a version heading: the changelog
    changelog = _chunks("changes.md", f"# Changelog\n\n## 2.0.0\n\n```python\n{OLD_CALLS}```\n")
    assert _check(RETRY, *changelog) == ()
    # an example in a section that is a source of the change
    guide = _guide()
    sourced = tuple(
        replace(c, sources=(Source("changelog", guide[0].section_id),)) for c in REMOVED
    )
    assert _check(RETRY, *guide, changes=sourced) == ()


def test_a_name_in_prose_must_be_a_whole_word() -> None:
    guide = _guide(prose="See method_whitelisting and appengines.")
    assert len(_check(RETRY, *guide)) == 2


@pytest.mark.parametrize(
    ("changes", "docs_version"),
    [
        # deprecated still works: not K4 (SPEC §18)
        (tuple(replace(c, kind="deprecated") for c in REMOVED), None),
        # added again later
        (REMOVED + tuple(replace(c, kind="added", version="2.1") for c in REMOVED), None),
        # the docs describe a version before the removal
        (REMOVED, "1.26"),
        # a removal of a name the inventory still has: it is about something inside it
        ((_change("acme.Retry"), _change("acme.Retry", "total")), None),
    ],
)
def test_no_finding(changes: tuple[Change, ...], docs_version: str | None) -> None:
    code = OLD_CALLS + "acme.Retry(total=3)\n"
    assert _check(RETRY, *_guide(code), changes=changes, docs_version=docs_version) == ()


def test_by_default_the_inventory_changes() -> None:
    inventory = replace(build_inventory([RETRY]).inventory, changes=REMOVED)
    guide = _guide()
    findings = check_calls_against_changes(example_call_records(guide, inventory), guide, inventory)
    assert len(findings) == 2
    assert (
        check_calls_against_changes(
            example_call_records(guide, inventory), guide, replace(inventory, changes=())
        )
        == ()
    )


@pytest.mark.parametrize(
    "page",
    [
        "# Migration guide from 1.x to 2.0\n\n## Retries\n\n",
        "# What's New in Acme 2.0?\n\n",
        "# News\n\n## Release 2.0.0 (released Apr 14, 2024)\n\n",
        "# News\n\n## [2.0.0] - 2024-01-01\n\n",
    ],
)
def test_old_code_on_a_history_page_gives_nothing(page: str) -> None:
    """The page's title or a version heading says so, even when no prose names the removal."""
    chunks = _chunks("page.md", f"{page}Before:\n\n```python\n{OLD_CALLS}```\n")
    assert _check(RETRY, *chunks) == ()


def test_a_removed_name_a_session_shows_failing_gives_nothing() -> None:
    session = """>>> import acme
>>> acme.Retry(method_whitelist={"GET"})
Traceback (most recent call last):
  ...
TypeError: unexpected keyword argument 'method_whitelist'
>>> acme.contrib.appengine.AppEngineManager(1)
Traceback (most recent call last):
  ...
AttributeError: module 'acme.contrib' has no attribute 'appengine'
"""
    chunks = _chunks("guide.md", f"# Guide\n\nRetries.\n\n```pycon\n{session}```\n")
    assert _check(RETRY, *chunks) == ()
    assert len(_check(RETRY, *_guide())) == 2  # the same calls without a traceback
