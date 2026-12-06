"""Which sections of the docs a PR changed, and what the run found in them (SPEC §7, §11).

A PR run's baseline is the main run of its base commit (`db.baseline`). Its sections are
compared with the PR run's by chunk: a chunk ID survives text edits (SPEC §6.1), and its
`content_hash` changes with its text. A section is `changed` when one of its chunks was added,
changed or removed, `added` or `removed` when all of them were.

The PR comment lists the changed sections with the claims of this run in them and the results
of their items per level, model and mode (SPEC §1): counts only, never pooled or averaged
across levels, models or modes (AGENTS.md). Everything
else of the run was reused where its inputs did not change (claims, NLI scores, answers); the
paired comparison with the baseline and the verdict come later (SCRUM-89).
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from notinspec.results import LEVELS, RunResults

type ChangeKind = Literal["added", "changed", "removed"]

MAX_LISTED = 10  # sections listed in the comment; the rest is a count


@dataclass(frozen=True)
class ChunkState:
    chunk_id: str
    section_id: str
    content_hash: str
    breadcrumb: str


@dataclass(frozen=True)
class SectionChange:
    section_id: str
    breadcrumb: str  # of its first chunk: this run's, or the baseline's for a removed section
    kind: ChangeKind
    chunk_ids: tuple[str, ...]  # this run's chunks of the section; () when removed


@dataclass(frozen=True)
class Baseline:
    """A PR run's baseline and the sections changed since it."""

    run_id: str  # the baseline run's public ID
    commit: str
    sections: int  # sections of this run
    changes: tuple[SectionChange, ...]


def changed_sections(
    before: Sequence[ChunkState], after: Sequence[ChunkState]
) -> tuple[SectionChange, ...]:
    """Sections whose chunks differ, in this run's docs order, then the removed ones in the
    baseline's order."""
    old = {c.chunk_id: c for c in before}
    old_sections, new_sections = _by_section(before), _by_section(after)
    out: list[SectionChange] = []
    for section_id, chunks in new_sections.items():
        previous = old_sections.get(section_id, [])
        ids = {c.chunk_id for c in chunks}
        if not previous:
            kind: ChangeKind | None = "added"
        elif ids != {c.chunk_id for c in previous} or any(
            old.get(c.chunk_id) is None or old[c.chunk_id].content_hash != c.content_hash
            for c in chunks
        ):
            kind = "changed"
        else:
            kind = None
        if kind is not None:
            out.append(SectionChange(section_id, chunks[0].breadcrumb, kind, tuple(sorted(ids))))
    for section_id, chunks in old_sections.items():
        if section_id not in new_sections:
            out.append(SectionChange(section_id, chunks[0].breadcrumb, "removed", ()))
    return tuple(out)


def changed_chunk_ids(before: Sequence[ChunkState], after: Sequence[ChunkState]) -> set[str]:
    """This run's chunks in the sections changed since the baseline (`changed_sections`). A PR
    run asks claims for all of them, also outside the claims sample (`claims.sample_chunks`),
    so every section its comment lists has claims."""
    return {i for change in changed_sections(before, after) for i in change.chunk_ids}


def _by_section(chunks: Iterable[ChunkState]) -> dict[str, list[ChunkState]]:
    sections: dict[str, list[ChunkState]] = {}
    for chunk in chunks:
        sections.setdefault(chunk.section_id, []).append(chunk)
    return sections


def render_changes(
    baseline: Baseline | None,
    *,
    base_sha: str | None,
    claims: Sequence[Mapping[str, Any]] | None = None,
    results: RunResults | None = None,
    baseline_url: str | None = None,
) -> str:
    """The PR comment's part about the baseline (Markdown, no trailing newline).

    `claims`: claims.json's grounded claims of this run; `results`: its results, when evaluated.
    """
    if baseline is None:
        if base_sha is None:
            return "No base commit was sent: the whole documentation was checked."
        return (
            f"No main run of the base commit `{base_sha[:7]}` yet: "
            "the whole documentation was checked."
        )
    main_run = f"[main run]({baseline_url})" if baseline_url else "main run"
    where = f"the {main_run} of the base commit `{baseline.commit[:7]}`"
    if not baseline.changes:
        return f"No section changed since {where}: everything was reused from earlier runs."
    kinds = Counter(c.kind for c in baseline.changes)
    split = ", ".join(f"{kinds[k]} {k}" for k in ("changed", "added", "removed") if kinds[k])
    lines = [
        f"**{len(baseline.changes)} of {baseline.sections} sections changed** since {where} "
        f"({split}). Claims, NLI scores and answers whose inputs did not change were reused.",
        "",
    ]
    for change in baseline.changes[:MAX_LISTED]:
        found = _found(change, claims, results)
        lines.append(f"- `{change.breadcrumb}` ({change.kind})" + (f": {found}" if found else ""))
    if len(baseline.changes) > MAX_LISTED:
        lines.append(f"- … and {len(baseline.changes) - MAX_LISTED} more, listed in the run.")
    return "\n".join(lines)


def _found(
    change: SectionChange,
    claims: Sequence[Mapping[str, Any]] | None,
    results: RunResults | None,
) -> str:
    chunks = set(change.chunk_ids)
    parts: list[str] = []
    if claims is not None and chunks:
        statuses = [c["status"] for c in claims if c["claim"]["chunk_id"] in chunks]
        kept = statuses.count("kept")
        if statuses:
            parts.append(f"{kept} claims kept, {len(statuses) - kept} dropped")
    if results is not None and chunks:
        items = {i.id for i in results.items if i.chunk_id in chunks}
        # one count per level × model × mode: never pooled (SPEC §1)
        evaluated: Counter[tuple[str, str, str]] = Counter()
        passed: Counter[tuple[str, str, str]] = Counter()
        for r in results.results:
            if r.item_id in items and r.status == "evaluated":
                evaluated[r.level, r.model, r.mode] += 1
                passed[r.level, r.model, r.mode] += bool(r.passed)
        models = [m.model for m in results.models]
        models += sorted({m for _, m, _ in evaluated} - set(models))
        modes: list[str] = list(results.modes)
        modes += sorted({md for _, _, md in evaluated} - set(modes))
        levels = []
        for lv in LEVELS:
            cells = [
                f"{m} ({md}) {passed[lv, m, md]}/{evaluated[lv, m, md]}"
                for m in models
                for md in modes
                if evaluated[lv, m, md]
            ]
            if cells:
                levels.append(f"{lv}: " + ", ".join(cells))
        if levels:
            parts.append("answers passed " + "; ".join(levels))
    return " · ".join(parts)
