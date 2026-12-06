"""K4 · call record vs. `Change` (SPEC §6.5): does a docs example use a removed name?

Deterministic. A `Change` of kind `removed` that holds in the docs' version (`active_changes`:
the latest change of the name, so a re-addition retires it) gives a finding for an example
call that uses the name, while the API reference no longer has it:

- `removed-symbol`: the call names a path of the project's packages that the inventory lacks,
  and a removal names it or a module or class it is in
  (`urllib3.contrib.appengine.AppEngineManager`);
- `removed-parameter`: the call passes a keyword its signature has no parameter for, and a
  removal names that parameter of that symbol (`Retry(method_whitelist=…)`).

A removal of a name the inventory still has is not used: a `versionremoved` directive on a
symbol is often about something inside it (python-telegram-bot's "Removed the deprecated
parameter `sticker_format`" sits on `StickerSet`), and the API reference says the name exists.

**Old code on purpose.** A changelog and a migration guide show the old call to explain the
change ("before: `Retry(method_whitelist=…)`"). An example gives no finding when its section
tells about the removal: it is on a history page (a version heading, a changelog or migration
guide title: `k1.changelog`), it is a source of the `Change`, or its prose names the removed
name. A `>>>` statement whose output is a `Traceback` fails on purpose and gives none either.

**Not reported: deprecations.** A deprecated name still works (SPEC §6.3), whether it may fail
the CI gate is open (SPEC §18), and a `deprecated` directive on a symbol is often about one of
its parameters or a coming type change (pydicom's `dcmwrite`: "`write_like_original` is
deprecated"; all 8 example calls of a deprecated pydicom symbol were such cases).

**Confidence.** `high` when the `Change` has a source other than the changelog (a version
directive, the spec). A `Change` known only from a *change* claim (`claims.changes_from_claims`)
waits for review by our team (SPEC §6.3), so its finding is `low` until then.

Pure: same examples, chunks, inventory and changes ⇒ equal findings, sorted by key.
"""

import re
from collections.abc import Iterable, Sequence

from notinspec.adapters.python import CallRecord, UnresolvedCall, failing_lines
from notinspec.chunking import Chunk, prose_sentences
from notinspec.crosscheck.k1 import call_evidence, call_versions, changelog
from notinspec.examples import Example, ExampleCallRecords
from notinspec.findings import Evidence, Finding, FindingKind
from notinspec.inventory import Change, Inventory, active_changes

# bump when a result can change for the same input (matching, skip rules, evidence)
# 2: history page titles and more version headings, tracebacks (review of #163)
K4_VERSION = 2


def check_calls_against_changes(
    examples: Iterable[tuple[Example, ExampleCallRecords]],
    chunks: Sequence[Chunk],
    inventory: Inventory,
    *,
    changes: Sequence[Change] | None = None,
    docs_version: str | None = None,
) -> tuple[Finding, ...]:
    """K4 findings for the call records of docs examples (`examples.example_call_records`).

    `changes`: the changes to check against, by default `inventory.changes` (version
    directives); add the candidates of `claims.changes_from_claims` to use the changelog too.
    `docs_version`: the version the docs describe; changes after it are left out (None: all).
    Sorted by key, one per key.
    """
    symbols = {s.path for s in inventory.symbols}
    packages = {path.split(".")[0] for path in symbols}
    removed = {
        key: change
        for key, change in active_changes(
            inventory.changes if changes is None else changes, docs_version
        ).items()
        if change.kind == "removed"
    }
    if not removed:
        return ()
    by_id = {c.id: c for c in chunks}
    sections: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        sections.setdefault(chunk.section_id, []).append(chunk)
    prose: dict[str, str] = {}
    versions = call_versions("k4", K4_VERSION)
    findings: dict[str, Finding] = {}

    def add(example: Example, call: CallRecord | UnresolvedCall, change: Change, name: str) -> None:
        section = example.section_id
        if section not in prose:
            prose[section] = " ".join(
                s.text
                for c in sorted(sections[section], key=lambda c: c.part)
                for s in prose_sentences(c)
            )
        if _explained(change, name, section, prose[section]):
            return
        finding = _finding(example, call, change, versions)
        findings.setdefault(finding.key, finding)

    for example, records in examples:
        if changelog(by_id[example.chunk_id]):
            continue
        failing = failing_lines(example.code, example.lang)
        for call in records.calls:
            if call.line in failing:
                continue
            for issue in call.issues:
                if issue.kind != "unknown-parameter":
                    continue
                change = removed.get((call.symbol, issue.detail))
                if change is not None:
                    add(example, call, change, issue.detail)
        for unresolved in records.unresolved:
            path = unresolved.path
            if unresolved.reason != "not-in-inventory" or path is None:
                continue
            if unresolved.line in failing:
                continue
            if path.split(".")[0] not in packages:
                continue
            change = _removed_owner(path, removed, symbols)
            if change is not None:
                add(example, unresolved, change, change.symbol.rsplit(".", 1)[-1])
    return tuple(sorted(findings.values(), key=lambda f: f.key))


def _removed_owner(
    path: str, removed: dict[tuple[str, str | None], Change], symbols: set[str]
) -> Change | None:
    """The removal of the path, or of the module or class it is in (longest first), if the
    inventory lacks that name."""
    parts = path.split(".")
    for cut in range(len(parts), 1, -1):
        name = ".".join(parts[:cut])
        if name in symbols:
            return None
        change = removed.get((name, None))
        if change is not None:
            return change
    return None


def _explained(change: Change, name: str, section: str, prose: str) -> bool:
    """Does the example's section tell about the removal (so its old code is on purpose)?"""
    if any(source.section_id == section for source in change.sources):
        return True
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", prose) is not None


def _finding(
    example: Example,
    call: CallRecord | UnresolvedCall,
    change: Change,
    versions: tuple[tuple[str, str], ...],
) -> Finding:
    name = f"{change.symbol}({change.parameter})" if change.parameter else change.symbol
    removal = f"removed in {change.version}"
    if change.replacement is not None:
        removal += f"; use `{change.replacement}` instead"
    if isinstance(call, CallRecord):
        evidence = call_evidence(example, call)
        message = f"{change.symbol}: the example passes `{change.parameter}`, {removal}"
        kind: FindingKind = "removed-parameter"
    else:
        evidence = _unresolved_evidence(example, call)
        message = f"{change.symbol}: the example calls `{call.symbol}`, {removal}"
        kind = "removed-symbol"
    source = change.sources[0]
    return Finding(
        check="K4",
        kind=kind,
        subject=change.symbol,
        message=message,
        confidence="low" if all(s.type == "changelog" for s in change.sources) else "high",
        evidence=(
            evidence,
            Evidence(
                "change",
                f"{name} {change.kind} {change.version}",
                f"{name} {removal}",
                source.section_id,
                pointer=source.pointer,
            ),
        ),
        versions=versions,
    )


def _unresolved_evidence(example: Example, call: UnresolvedCall) -> Evidence:
    line = example.code.splitlines()[call.line - 1].strip()
    return Evidence(
        "call_record",
        f"{example.id}/{call.index}",
        line,
        example.section_id,
        chunk_id=example.chunk_id,
        quote=line,
    )
