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

Skipped as well:

- examples in a changelog section (under a version heading, `2.0.0 (2023-04-26)`): old code
  is history there;
- an issue the API description itself explains, because the signature line leaves out what its
  `Parameters` entries document (hydra-zen writes `zen(func, /, pre_call, ZenWrapper)`, with
  no defaults, and documents `unpack_kwargs`, `exclude`, … below it; 74 issues of hydra-zen's
  examples, all on `zen()`):
  - an unknown keyword that an entry documents;
  - a missing parameter whose entry says it is optional or has a default (`optional`,
    `default=`);
- a keyword whose parameter the docs say was removed: K4 reports it (`removed-parameter`).

Pure: same examples, chunks and inventory ⇒ equal findings, sorted by key.
"""

import re
import textwrap
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from notinspec.adapters.python import PYTHON_ADAPTER_VERSION, CallRecord
from notinspec.chunking import Chunk
from notinspec.claims import heading_version
from notinspec.examples import EXAMPLES_VERSION, Example, ExampleCallRecords
from notinspec.findings import Evidence, Finding, FindingKind
from notinspec.inventory import Change, Inventory, Signature, active_changes

# numpydoc: "bool, optional (default=False)", "Optional[str]"
_OPTIONAL = re.compile(r"\boptional\b|\bdefault\b", re.IGNORECASE)

# bump when a result can change for the same input (issue kinds, skip rules, evidence)
K1_VERSION = 1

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
    versions = call_versions("k1", K1_VERSION)
    findings: dict[str, Finding] = {}
    for example, records in examples:
        if changelog(by_id[example.chunk_id]):
            continue
        for call in records.calls:
            symbol = symbols[call.symbol]
            if call.signature is None:
                continue
            documented = descriptions.get(call.symbol)
            entries = documented.entries if documented is not None else {}
            signature = symbol.signatures[call.signature]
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
    """Is the chunk under a version heading (`2.0.0 (2023-04-26)`)? Old code is history there."""
    return heading_version(chunk) is not None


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
