"""K1 · call record vs. signature (SPEC §6.5): does a call in a docs example fit the signature?

Deterministic: the Python adapter already binds every call of an example to the documented
signature (`adapters.python.normalize`) and lists what does not fit as `CallIssue`s. K1 turns
the issues that mean "this call fails with the signature the docs show" into findings, one per
call and kind, confidence `high`. The issue kind is the finding kind:

- `unknown-parameter`: a keyword the signature has no parameter (and no `**kwargs`) for;
- `too-many-positional`: more positional arguments than the signature has room for;
- `multiple-values`: one parameter given both positionally and by keyword;
- `missing-required`: a parameter without a default left out.

Not reported, because on urllib3, trio, hydra-zen and the corpus (`core/examples/sphinx/
CORPUS.md`) they were not errors in the docs:

- `wrong-module`: networkx's examples call `nx.community.louvain_communities`, documented as
  `networkx.algorithms.community.louvain.louvain_communities`; the package re-exports it
  (15 of 15, and 1 of 1 in MyST-Parser). An example that writes an import path documents that
  path, and only running the code could tell it wrong;
- `not-callable`: networkx's `G.edges(data=True)` calls a property whose value is callable
  (17 of 17);
- `unpacked` (`f(**kw)`: what it binds is unknown) and `documented-alias` (no error, #87);
- a call the inventory has no symbol for (`UnresolvedCall`): mostly members inherited from a
  base class (#88) and variables of unknown type, not an error in the docs (urllib3: 11, 10 of
  them inherited, 1 `urllib3.HTTPHeaderDict`, which the API reference does not document).

Skipped as well, because the call is old or wrong on purpose:

- examples on a history page: under a version heading (`2.0.0 (2023-04-26)`, `v1.2`,
  `Release 7.3.0 (released …)`, `Version 2.0`, `1.0.0 - 2024-01-01`, `[1.0.0] - …`) or on a
  page whose title names a changelog, release notes, what's new, a migration, upgrade or
  porting guide, or deprecations (Django's "Porting your apps from Django 0.96 to 1.0",
  SQLAlchemy's "What's New in SQLAlchemy 1.0?", pytest's "Deprecations and Removals");
- a `>>>` statement whose output is a `Traceback` (`adapters.python.failing_lines`);

and because the call or the signature is not what it seems (corpus 2: Django, pytest,
SQLAlchemy):

- a signature line with fewer parameters than its `Parameters` entries document: written
  without parentheses (`.. py:function:: foo`) or not readable by autodoc (C, Cython), it
  shows `()`, or it shows a part of them (hydra-zen's `zen(func, /, pre_call, ZenWrapper)`
  leaves out 5 of its 8 entries: all 74 issues of its examples). Without entries the line is
  all the docs say, so Sphinx's `prefixed_warnings()` called with an argument is reported;
- a symbol with a signature our reader could not split into parameters (a name that is not an
  identifier: SQLAlchemy's `checkfirst: Union[bool, CheckFirst]=<CheckFirst.ALL: 62>` gives
  `CheckFirst]`, Django's `register(*tags)(function)`): which overload the call meant is
  unknown;
- a class signature that lists base classes (Django's `Atom1Feed(SyndicationFeed)`): every
  parameter is a documented class's name without a default;
- a call with a `wrong-module` issue: another symbol of the same name may be meant (Django's
  `messages.debug` bound to `context_processors.debug`);
- a bare name the example never binds or imports, bound to the symbol of that name (`name`),
  unless the example is on the page that describes the symbol (Sphinx's `prefixed_warnings(…)`
  under its own signature): elsewhere it is a guess (Django's coding style page calls a
  placeholder `get_user()`), and a builtin's name is never the symbol (`set()` is not Django's
  `cache.set`);
- an issue the API description itself explains, because the signature line leaves out what its
  `Parameters` entries document (a line as long as its entries can still lack defaults):
  - an unknown keyword that an entry documents;
  - a missing parameter whose entry says it is optional or has a default (`optional`,
    `default=`);
- a keyword whose parameter the docs say was removed: K4 reports it (`removed-parameter`);

and because the call or the signature is not what it seems (corpus 3: click, attrs):

- a method called through its class, `click.Group.get_command(self, ctx, matches[0])`: the
  first argument is the instance, so every argument binds one place off;
- a signature without parameters whose description names another documented symbol of the same
  name: an alias written without a parameter list (attrs' `.. function:: attr.fields_dict`,
  "Same as `attrs.fields_dict`", shows `attr.fields_dict()`).

Pure: same examples, chunks and inventory ⇒ equal findings, sorted by key.
"""

import builtins
import re
import textwrap
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from notinspec.adapters.python import (
    CLASS_KINDS,
    PYTHON_ADAPTER_VERSION,
    CallRecord,
    failing_lines,
)
from notinspec.chunking import Chunk
from notinspec.claims import heading_version
from notinspec.examples import EXAMPLES_VERSION, Example, ExampleCallRecords
from notinspec.findings import Evidence, Finding, FindingKind
from notinspec.inventory import Change, Inventory, Signature, Symbol, active_changes

# numpydoc: "bool, optional (default=False)", "Optional[str]"
_OPTIONAL = re.compile(r"\boptional\b|\bdefault\b", re.IGNORECASE)

# a version heading of a changelog: "2.0.0 (2023-04-26)", "v1.2", "Release 7.3.0 (released …)",
# "Version 2.0", "1.0.0 - 2024-01-01", "[1.0.0] - 2024-01-01"
_VERSION_HEADING = re.compile(
    r"(?:version\s+|release\s+)?\[?v?\d+(?:\.\d+)+[\w.+-]*\]?(?:\s*\(.*\)|\s+[-\u2013\u2014:]\s*.*)?",
    re.IGNORECASE,
)
# a page title of old code on purpose: "Changelog", "0.4 Changelog", "Release history", "What's New
# in SQLAlchemy 2.0?", "Migration guide from 2.X to 3.0", "Porting your apps …", "Deprecations"
_HISTORY_TITLE = re.compile(
    r"change ?log|\bchanges\b|\bhistory\b|\brelease (?:notes|history|log)\b|^releases$"
    r"|\bwhat\W?s new\b|\bmigration guide\b|\bmigrating\b|\bupgrad(?:e|ing)\b|\bporting\b"
    r"|\bdeprecat(?:ed|ions?)\b",
    re.IGNORECASE,
)
_BUILTINS = frozenset(dir(builtins))

# bump when a result can change for the same input (issue kinds, skip rules, evidence)
# 2: history pages, tracebacks, short or unreadable signatures, base classes, wrong module,
#    builtins (review of #163)
# 3: methods called through their class, aliases without a parameter list (corpus 3)
K1_VERSION = 3

_REPORTED: dict[str, FindingKind] = {
    "unknown-parameter": "unknown-parameter",
    "too-many-positional": "too-many-positional",
    "multiple-values": "multiple-values",
    "missing-required": "missing-required",
}


@dataclass(frozen=True)
class ApiDescription:
    """Where the docs show a symbol's signature, and the `Parameters` entries below it."""

    chunk: Chunk  # the chunk with its first signature line
    # name → the entry's name and type as written ("pre_call Optional[…]"); a numpydoc entry of
    # several names ("u_of_edge, v_of_edge") counts for each
    entries: dict[str, str]


def check_calls_against_signatures(
    examples: Iterable[tuple[Example, ExampleCallRecords]],
    chunks: Sequence[Chunk],
    inventory: Inventory,
    *,
    changes: Sequence[Change] | None = None,
    docs_version: str | None = None,
) -> tuple[Finding, ...]:
    """K1 findings for the call records of docs examples (`examples.example_call_records`).

    `changes` (default `inventory.changes`) and `docs_version` are those given to K4: a keyword
    K4 reports as a removed parameter is left to K4. Sorted by key, one per key.
    """
    symbols = {s.path: s for s in inventory.symbols}
    descriptions = api_descriptions(chunks)
    by_id = {c.id: c for c in chunks}
    removed = {
        key
        for key, change in active_changes(
            inventory.changes if changes is None else changes, docs_version
        ).items()
        if change.kind == "removed" and key[1] is not None
    }
    classes = {s.path.rsplit(".", 1)[-1] for s in inventory.symbols if s.kind in CLASS_KINDS}
    by_name: dict[str, set[str]] = defaultdict(set)
    for path in symbols:
        by_name[path.rsplit(".", 1)[-1]].add(path)
    versions = call_versions("k1", K1_VERSION)
    findings: dict[str, Finding] = {}
    for example, records in examples:
        if changelog(by_id[example.chunk_id]):
            continue
        failing = failing_lines(example.code, example.lang)
        for call in records.calls:
            symbol = symbols[call.symbol]
            if call.signature is None or call.line in failing:
                continue
            documented = descriptions.get(call.symbol)
            entries = documented.entries if documented is not None else {}
            signature = symbol.signatures[call.signature]
            own_page = documented is not None and (
                documented.chunk.source == by_id[example.chunk_id].source
            )
            if not _trusted(example, call, symbol, signature, entries, classes, own_page):
                continue
            if _through_class(example, call, symbol, symbols) or _alias(
                call.symbol, signature, documented, by_name
            ):
                continue
            by_kind: dict[FindingKind, list[str]] = defaultdict(list)
            for issue in call.issues:
                kind = _REPORTED.get(issue.kind)
                if kind is None:
                    continue
                if kind == "unknown-parameter" and (
                    (call.symbol, issue.detail) in removed or issue.detail in entries
                ):
                    continue
                if kind == "missing-required" and _OPTIONAL.search(entries.get(issue.detail, "")):
                    continue
                by_kind[kind].append(issue.detail)
            for kind, details in by_kind.items():
                finding = Finding(
                    check="K1",
                    kind=kind,
                    subject=call.symbol,
                    message=_message(kind, call.symbol, details, signature_text(signature)),
                    confidence="high",
                    evidence=(
                        call_evidence(example, call),
                        _signature_evidence(call.symbol, call.signature, signature, documented),
                    ),
                    versions=versions,
                )
                findings.setdefault(finding.key, finding)
    return tuple(sorted(findings.values(), key=lambda f: f.key))


def call_versions(check: str, version: int) -> tuple[tuple[str, str], ...]:
    """What a finding about a call record depends on besides its input."""
    return (
        (check, str(version)),
        ("examples", str(EXAMPLES_VERSION)),
        ("python_adapter", str(PYTHON_ADAPTER_VERSION)),
    )


def changelog(chunk: Chunk) -> bool:
    """Is the chunk on a history page (a version heading above it, or a page title of a
    changelog, migration guide, …)? Old code is shown on purpose there."""
    if heading_version(chunk) is not None:
        return True
    headings = [h.strip() for h in chunk.breadcrumb.split(" > ")[1:]]
    if headings and _HISTORY_TITLE.search(headings[0]):
        return True
    return any(_VERSION_HEADING.fullmatch(h) for h in headings)


def _trusted(
    example: Example,
    call: CallRecord,
    symbol: Symbol,
    signature: Signature,
    entries: dict[str, str],
    classes: set[str],
    own_page: bool,
) -> bool:
    """Are the call's target and its signature what they seem (module docstring)?
    `own_page`: the example is on the page that describes the symbol."""
    if len(signature.parameters) < len(entries):  # the line leaves parameters out
        return False
    if any(not p.name.isidentifier() for s in symbol.signatures for p in s.parameters):
        return False
    if (
        symbol.kind in CLASS_KINDS
        and signature.parameters
        and all(p.name in classes and p.default is None for p in signature.parameters)
    ):
        return False  # base classes: `Atom1Feed(SyndicationFeed)`
    if any(issue.kind == "wrong-module" for issue in call.issues):
        return False
    name = call.symbol.rsplit(".", 1)[-1]
    if call.resolved_by != "name" or not re.search(
        rf"(?<![\w.]){re.escape(name)}\s*\(", call_code(example, call)
    ):
        return True  # bound by an import, a variable, or a package name (`pytest.mark.x`)
    return own_page and name not in _BUILTINS


def _through_class(
    example: Example, call: CallRecord, symbol: Symbol, symbols: dict[str, Symbol]
) -> bool:
    """A method called through its class (`Group.get_command(self, ctx, name)`): its first
    argument is the instance, which the signature leaves out. Not a method of an object the docs
    describe as a value (Django's `apps.get_model`)."""
    if symbol.kind != "method" or "." not in call.symbol:
        return False
    owner, name = call.symbol.rsplit(".", 1)
    if owner not in symbols or symbols[owner].kind not in CLASS_KINDS:
        return False
    cls = owner.rsplit(".", 1)[-1]
    return (
        re.search(
            rf"(?<!\w){re.escape(cls)}\s*\.\s*{re.escape(name)}\s*\(", call_code(example, call)
        )
        is not None
    )


def _alias(
    path: str,
    signature: Signature,
    documented: ApiDescription | None,
    by_name: dict[str, set[str]],
) -> bool:
    """A signature without parameters whose description names another documented symbol of the
    same name: an alias written without a parameter list ("Same as `attrs.fields_dict`")."""
    if signature.parameters or documented is None:
        return False
    name = path.rsplit(".", 1)[-1]
    return any(
        re.search(rf"(?<![\w.]){re.escape(other)}(?!\w)", documented.chunk.text)
        for other in by_name.get(name, ())
        if other != path
    )


def call_code(example: Example, call: CallRecord) -> str:
    """The call as the example writes it, its lines dedented (a `pycon` prompt included)."""
    lines = example.code.splitlines()[call.line - 1 : call.end_line]
    return textwrap.dedent("\n".join(lines)).strip()


def call_evidence(example: Example, call: CallRecord) -> Evidence:
    code = call_code(example, call)
    return Evidence(
        "call_record",
        f"{example.id}/{call.index}",
        code,
        example.section_id,
        chunk_id=example.chunk_id,
        quote=code,
    )


def signature_text(signature: Signature) -> str:
    if signature.text is not None:
        return signature.text
    return "(" + ", ".join(p.name for p in signature.parameters) + ")"


def api_descriptions(chunks: Sequence[Chunk]) -> dict[str, ApiDescription]:
    """Symbol path → the chunk with its first signature line and its `Parameters` entries.

    An entry belongs to the signature lines just before it in its section (a method described
    inside a class has its own lines, so its entries are its own).
    """
    first: dict[str, Chunk] = {}
    entries: dict[str, dict[str, str]] = defaultdict(dict)
    by_section: dict[str, list[Chunk]] = defaultdict(list)
    for chunk in chunks:
        by_section[chunk.section_id].append(chunk)
    for parts in by_section.values():
        current: list[str] = []
        previous_was_signature = False
        for chunk in sorted(parts, key=lambda c: c.part):
            for block in chunk.blocks:
                if block.kind == "signature":  # a line, or its return type, type or default
                    if block.objtype and block.name:
                        if not previous_was_signature:
                            current = []
                        current.append(block.name)
                        first.setdefault(block.name, chunk)
                        previous_was_signature = True
                    continue
                previous_was_signature = False
                if block.kind == "field" and block.field == "param" and block.name:
                    text = f"{block.name} {block.type or ''}".strip()
                    for name in block.name.split(":")[0].split(","):
                        for path in current:
                            entries[path].setdefault(name.strip().lstrip("*"), text)
    return {path: ApiDescription(chunk, entries[path]) for path, chunk in first.items()}


def _signature_evidence(
    path: str, number: int, signature: Signature, documented: ApiDescription | None
) -> Evidence:
    text = signature_text(signature)
    section = signature.sources[0].section_id if signature.sources else None
    chunk = documented.chunk if documented is not None else None
    if chunk is not None and section is None:
        section = chunk.section_id
    return Evidence(
        "signature",
        f"{path}#{number}",
        text,
        section,
        pointer=signature.sources[0].pointer if signature.sources else None,
        chunk_id=chunk.id if chunk is not None and chunk.section_id == section else None,
        quote=text,
    )


def _message(kind: FindingKind, path: str, details: list[str], signature: str) -> str:
    names = ", ".join(f"`{d}`" for d in details)
    if kind == "unknown-parameter":
        what = f"passes {names}, which the signature `{signature}` has no parameter for"
    elif kind == "too-many-positional":
        what = (
            f"passes more positional arguments than the signature `{signature}` takes "
            f"(no place for {names})"
        )
    elif kind == "multiple-values":
        what = f"gives {names} both positionally and by keyword (signature `{signature}`)"
    else:
        what = f"leaves out {names}, which the signature `{signature}` requires"
    return f"{path}: the example {what}"
