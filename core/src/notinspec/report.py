"""Ingestion artifacts using the Action's filenames, with no invented model scores.

results.json keeps the mock server's v0 envelope, extended by stage and ingestion metadata.
The not-evaluated verdict is a prototype extension, not a passing LLM evaluation.
"""

import html
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import quote, urlencode

from notinspec import __version__, scoring_groups
from notinspec.adapters.canonical import canonical_json
from notinspec.chunking import Chunk
from notinspec.claims import (
    STATUSES,
    ClaimsRun,
    ExtractionFailure,
    ExtractionResult,
    GroundedClaim,
)
from notinspec.cost import RunCost, headline, role_rows
from notinspec.ingestion import Ingestion
from notinspec.inventory import Source, Symbol
from notinspec.results import LEVELS, Mode, Result, RunResults, SectionCell, Tally

COMMENT_MARKER = "<!-- notinspec -->"
NOT_EVALUATED = "LLM evaluation has not run. No L0-L4 scores or regression verdict are available."
# where the regression verdict goes in the PR comment (role 7, SPEC §7); invisible until then
VERDICT_SLOT = "<!-- notinspec:verdict -->"


def build_results(ingestion: Ingestion, root: Path, *, commit: str | None = None) -> dict[str, Any]:
    """`commit`: given by the caller (an upload: the OIDC token's `sha`); default:
    NOTINSPEC_COMMIT, then `git rev-parse HEAD` in `root`."""
    commit = commit or os.environ.get("NOTINSPEC_COMMIT") or _git_head(root)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("the commit must be a 40-character lowercase SHA (NOTINSPEC_COMMIT)")
    return {
        "schema_version": 0,
        "tool": {"name": "notinspec", "version": __version__},
        "repo": os.environ.get("GITHUB_REPOSITORY", "local/local"),
        "commit": commit,
        "ref": os.environ.get("GITHUB_REF", ""),
        "event": os.environ.get("GITHUB_EVENT_NAME", "local"),
        "pr": int(os.environ["NOTINSPEC_PR"]) if os.environ.get("NOTINSPEC_PR") else None,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "stage": "ingestion",
        "docs": {
            "project": ingestion.project,
            "files": [f.source for f in ingestion.files],
            "input_hash": ingestion.input_hash,
            "config_hash": ingestion.config_hash,
        },
        "ingestion": {
            "artifact": "ingestion.json",
            "files": len(ingestion.files),
            "chunks": len(ingestion.chunks),
            "sections": len({c.section_id for c in ingestion.chunks}),
            "operations": sum(len(i.spec.operations) for i in ingestion.openapi),
            "symbols": len(ingestion.inventory.symbols),
            "changes": len(ingestion.inventory.changes),
            "conflicts": len(ingestion.conflicts),
            "warnings": list(ingestion.warnings),
        },
        "results": [],
        "findings": [],
        "verdict": "not-evaluated",
        "reasons": [NOT_EVALUATED],
    }


def write_artifacts(output: Path, ingestion: Ingestion, results: dict[str, Any]) -> None:
    artifacts = {
        "ingestion.json": canonical_json(ingestion, pretty=True),
        "results.json": canonical_json(results, pretty=True),
        "comment.md": render_comment(results).encode("utf-8"),
        "report.html": render_report(ingestion).encode("utf-8"),
    }
    output.mkdir(parents=True, exist_ok=True)
    for name in artifacts:
        path = output / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"output artifact must be a regular file: {path}")
    _publish(output, artifacts)


def _publish(output: Path, artifacts: dict[str, bytes]) -> None:
    """Stage every artifact before replacing any old one; roll back publication failures.

    Only our named artifacts are replaced; unrelated files in output are preserved. This
    handles ordinary I/O errors, not process termination or simultaneous writers.
    """
    output = output.resolve()
    staging = Path(tempfile.mkdtemp(prefix=".notinspec-", dir=output)).resolve()
    if staging.parent != output:
        raise ValueError("artifact staging directory must be inside output")
    cleanup = True
    backups: list[str] = []
    published: list[str] = []
    try:
        for name, data in artifacts.items():
            (staging / name).write_bytes(data)
        try:
            for name in artifacts:
                target = output / name
                if target.exists():
                    target.replace(staging / f"previous-{name}")
                    backups.append(name)
            for name in artifacts:
                (staging / name).replace(output / name)
                published.append(name)
        except OSError as exc:
            errors: list[str] = []
            for name in reversed(published):
                try:
                    (output / name).unlink()
                except OSError as error:
                    errors.append(str(error))
            for name in reversed(backups):
                try:
                    (staging / f"previous-{name}").replace(output / name)
                except OSError as error:
                    errors.append(str(error))
            if errors:
                cleanup = False  # leave the backups available for recovery
                raise OSError(f"cannot restore all artifacts; backups kept in {staging}") from exc
            raise
    finally:
        if cleanup:
            shutil.rmtree(staging)


def render_comment(results: dict[str, Any]) -> str:
    counts = results["ingestion"]
    lines = [
        COMMENT_MARKER,
        "**NOT-IN-SPEC: ingestion completed; model evaluation not run.**",
        "",
        f"{counts['files']} files, {counts['sections']} sections, "
        f"{counts['chunks']} chunks, {counts['operations']} OpenAPI operations.",
        f"Inventory: {counts['symbols']} symbols, {counts['changes']} changes, "
        f"{counts['conflicts']} conflicts between sources.",
        "",
        NOT_EVALUATED,
        "",
        "Details: `ingestion.json`. All configured inputs were processed (no incremental diff).",
    ]
    if counts["warnings"]:
        lines += ["", "Warnings:", *[f"- {w}" for w in counts["warnings"]]]
    return "\n".join(lines) + "\n"


_STYLE = (
    ":root{color-scheme:light dark;--fg:#1f2328;--bg:#fff;--muted:#59636e;--line:#d0d7de;"
    "--code:#f6f8fa;--note:#fff3cd;--bad:#b42318}"
    "@media (prefers-color-scheme:dark){:root{--fg:#e6edf3;--bg:#0d1117;--muted:#9198a1;"
    "--line:#3d444d;--code:#161b22;--note:#3b2e00;--bad:#ff7b72}}"
    "body{font:15px/1.45 system-ui,sans-serif;max-width:1100px;margin:2rem auto;"
    "padding:0 1rem;color:var(--fg);background:var(--bg)}"
    "aside{padding:.75rem 1rem;background:var(--note)}"
    "table{border-collapse:collapse;margin:.5rem 0}"
    "td,th{border:1px solid var(--line);padding:.2rem .5rem;text-align:left;vertical-align:top}"
    "td,li,summary{overflow-wrap:anywhere}"
    "h2{margin-top:2rem;border-bottom:2px solid var(--line)}"
    "details.chunk{border-bottom:1px solid var(--line);padding:.3rem 0}"
    "summary{cursor:pointer}.meta{color:var(--muted);font-size:13px}"
    ".over{color:var(--bad);font-weight:600}"
    "pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--code);padding:.75rem;"
    "font:13px/1.4 ui-monospace,Consolas,monospace}"
)


def render_report(ingestion: Ingestion) -> str:
    """Plain HTML for reviewing chunks by eye (SPEC §6.1).

    No scripts and no external files, so it opens from a CI artifact as is and stays
    usable for thousands of chunks; every input-derived string is HTML-escaped.
    """
    chunks = ingestion.chunks
    documents: dict[str, list[Chunk]] = {}
    for chunk in chunks:  # document order: the order of the chunks
        documents.setdefault(chunk.source, []).append(chunk)
    counts = {
        "files": len(ingestion.files),
        "documents with chunks": len(documents),
        "chunks": len(chunks),
        "sections": len({c.section_id for c in chunks}),
        "oversized chunks": sum(c.oversized for c in chunks),
        "OpenAPI operations": sum(len(i.spec.operations) for i in ingestion.openapi),
        "inventory symbols": len(ingestion.inventory.symbols),
        "inventory changes": len(ingestion.inventory.changes),
        "inventory conflicts": len(ingestion.conflicts),
        "warnings": len(ingestion.warnings),
    }
    out = [
        "<!doctype html><html lang=en><meta charset=utf-8>",
        "<meta name=viewport content='width=device-width,initial-scale=1'>",
        f"<title>{_e(ingestion.project)} · NOT-IN-SPEC chunks</title><style>{_STYLE}</style>",
        f"<h1>{_e(ingestion.project)}: documentation chunks</h1>",
        f"<aside>{NOT_EVALUATED}</aside>",
        "<table>",
        *(f"<tr><th>{name}<td>{value}" for name, value in counts.items()),
        f"<tr><th>input hash<td><code>{_e(ingestion.input_hash)}</code>",
        f"<tr><th>chunker<td>v{ingestion.chunker_version}, soft limit {ingestion.soft_limit}",
        f"<tr><th>inventory builder<td>v{ingestion.inventory_builder_version}",
        *(
            [
                f"<tr><th>Sphinx<td>{_e(ingestion.sphinx.version)} "
                f"(reader v{ingestion.sphinx.reader_version})"
            ]
            if ingestion.sphinx
            else []
        ),
        "</table>",
        "<p>Full data: <a href=ingestion.json>ingestion.json</a>.</p>",
        *_warnings(ingestion.warnings),
        *_inventory(ingestion),
        "<h2>Documents</h2><ol>",
        *(
            f"<li><a href='#d{n}'>{_e(source)}</a> <span class=meta>{len(items)} chunks</span>"
            for n, (source, items) in enumerate(documents.items(), 1)
        ),
        "</ol>" if documents else "</ol><p>No chunks.</p>",
        f"<details><summary>Input files ({len(ingestion.files)})</summary><ul>",
        *(f"<li>{_e(f.source)} <span class=meta>{_e(f.kind)}</span>" for f in ingestion.files),
        "</ul></details>",
    ]
    for n, (source, items) in enumerate(documents.items(), 1):
        out.append(f"<h2 id=d{n}>{_e(source)}</h2>")
        out.extend(_chunk(chunk) for chunk in items)
    out.append("</html>\n")
    return "\n".join(out)


def _warnings(warnings: tuple[str, ...]) -> list[str]:
    """Reader warnings end in "(3x)"; `unknown node` ones go first: the reader missed content."""
    rows: list[tuple[bool, str, int]] = []
    for warning in warnings:
        match = re.fullmatch(r"(.*) \((\d+)x\)", warning)
        message, count = (match[1], int(match[2])) if match else (warning, 1)
        rows.append(("unknown node" not in message, message, count))
    if not rows:
        return ["<h2>Warnings</h2><p>None.</p>"]
    return [
        "<h2>Warnings</h2><table><tr><th>Warning<th>Count",
        *(f"<tr><td>{_e(message)}<td>{count}" for _, message, count in sorted(rows)),
        "</table>",
    ]


def _inventory(ingestion: Ingestion) -> list[str]:
    """Symbols, changes and conflicts, each linked to the chunk it was read from (SPEC §6.3)."""
    inventory = ingestion.inventory
    first_chunk: dict[str, str] = {}
    for chunk in ingestion.chunks:
        first_chunk.setdefault(chunk.section_id, chunk.id)

    def where(sources: tuple[Source, ...]) -> str:
        links = [
            f"<a href='#c-{_e(first_chunk[s.section_id])}'>{_e(s.type)}</a>"
            if s.section_id in first_chunk
            else _e(s.type)
            for s in sources
        ]
        return ", ".join(links)

    out = ["<h2>Inventory</h2>"]
    if not inventory.symbols and not inventory.changes:
        return [*out, "<p>No API descriptions.</p>"]
    kinds = Counter(s.kind for s in inventory.symbols)
    out.append("<p>" + " · ".join(f"{_e(kind)} {n}" for kind, n in sorted(kinds.items())) + "</p>")
    out.append(f"<h3>Changes ({len(inventory.changes)})</h3>")
    if inventory.changes:
        out.append(
            "<table><tr><th>symbol<th>parameter<th>kind<th>version<th>replacement"
            "<th>removal planned<th>sources"
        )
        out += [
            f"<tr><td><code>{_e(c.symbol)}</code><td>{_e(c.parameter or '')}<td>{c.kind}"
            f"<td>{_e(c.version)}<td>{_e(c.replacement or '')}<td>{_e(c.removal_planned or '')}"
            f"<td>{where(c.sources)}"
            for c in inventory.changes
        ]
        out.append("</table>")
    out.append(f"<h3>Conflicts between sources ({len(ingestion.conflicts)})</h3>")
    if ingestion.conflicts:
        out.append("<table><tr><th>subject<th>attribute<th>kept<th>other<th>other's sources")
        out += [
            f"<tr><td><code>{_e(c.subject)}</code><td>{_e(c.attribute)}<td>{_e(c.kept or '')}"
            f"<td>{_e(c.other or '')}<td>{where(c.sources)}"
            for c in ingestion.conflicts
        ]
        out.append("</table>")
    out += [
        f"<details><summary>Symbols ({len(inventory.symbols)})</summary>",
        "<table><tr><th>symbol<th>kind<th>signatures<th>sources",
        *(_symbol(s, where(s.sources)) for s in inventory.symbols),
        "</table></details>",
    ]
    return out


def _symbol(symbol: Symbol, where: str) -> str:
    signatures = "<br>".join(f"<code>{_e(s.text or '')}</code>" for s in symbol.signatures)
    return f"<tr><td><code>{_e(symbol.path)}</code><td>{_e(symbol.kind)}<td>{signatures}<td>{where}"


def _chunk(chunk: Chunk) -> str:
    kinds = Counter(block.kind for block in chunk.blocks)
    meta = [f"part {chunk.part}/{chunk.parts}", f"{chunk.tokens} tokens"]
    meta += [f"{kind} {n}" for kind, n in kinds.items()]
    oversized = " <span class=over>oversized</span>" if chunk.oversized else ""
    return (
        f"<details class=chunk id='c-{_e(chunk.id)}'><summary>{_e(chunk.breadcrumb)} "
        f"<span class=meta>{' · '.join(meta)}</span>{oversized}</summary>"
        f"<p class=meta>id {_e(chunk.id)} · section {_e(chunk.section_id)} · "
        f"lines {chunk.start_line}–{chunk.end_line}</p>"
        f"<pre>{_e(chunk.text)}</pre>{_fields(chunk)}</details>"
    )


def _fields(chunk: Chunk) -> str:
    """API reference entries as the reader typed them: check name / type / field by eye."""
    fields = [b for b in chunk.blocks if b.field is not None]
    if not fields:
        return ""
    rows = "".join(
        f"<tr><td>{_e(b.field or '')}<td>{_e(b.name or '')}<td>{_e(b.type or '')}<td>{b.kind}"
        for b in fields
    )
    return f"<table class=fields><tr><th>field<th>name<th>type<th>kind{rows}</table>"


def _e(text: str) -> str:
    return html.escape(text, quote=True)


def _git_head(root: Path) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "0" * 40


def claim_counts(run: ClaimsRun) -> dict[str, dict[str, int]]:
    """Claims per extractor and status, every extractor and status listed (zeros too).

    Extractors in run order, statuses in STATUSES order. An extractor that produced no claims
    (quota used up, every chunk failed) still has its row.
    """
    zeros: dict[str, int] = dict.fromkeys(STATUSES, 0)
    counts = {r.extractor.name: dict(zeros) for r in run.results}
    for claim in run.claims:
        row = counts.setdefault(claim.claim.extractor, dict(zeros))
        row[claim.status] += 1
    return counts


_CLAIMS_NOTE = (
    "Claims extracted by LLMs and grounded by code and a local NLI model (SPEC §6.4). "
    "Dropped claims are listed with their reason. No L0-L4 scores."
)
_CLAIM_STYLE = (
    ".kept{color:var(--ok);font-weight:600}.dropped{color:var(--muted)}"
    "td.claim{min-width:16rem}td.num{text-align:right;white-space:nowrap}"
    ":root{--ok:#1a7f37}@media (prefers-color-scheme:dark){:root{--ok:#3fb950}}"
)


def render_claims(ingestion: Ingestion, chunks: Sequence[Chunk], run: ClaimsRun) -> str:
    """claims.html: every claim of a `claims run` with its status, by document and chunk.

    Plain HTML like report.html: no scripts, every input-derived string escaped.
    """
    by_chunk: dict[str, list[GroundedClaim]] = {}
    for claim in run.claims:
        by_chunk.setdefault(claim.claim.chunk_id, []).append(claim)
    failures: dict[str, list[ExtractionFailure]] = {}
    for result in run.results:
        for failure in result.failures:
            failures.setdefault(failure.chunk_id, []).append(failure)
    documents: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        if chunk.id in by_chunk or chunk.id in failures:
            documents.setdefault(chunk.source, []).append(chunk)

    counts = claim_counts(run)
    versions = run.versions
    head = "".join(f"<th>{_e(s)}" for s in STATUSES)
    out = [
        "<!doctype html><html lang=en><meta charset=utf-8>",
        "<meta name=viewport content='width=device-width,initial-scale=1'>",
        f"<title>{_e(ingestion.project)} · NOT-IN-SPEC claims</title>",
        f"<style>{_STYLE}{_CLAIM_STYLE}</style>",
        f"<h1>{_e(ingestion.project)}: claims</h1>",
        f"<aside>{_CLAIMS_NOTE}</aside>",
        "<table>",
        f"<tr><th>input hash<td><code>{_e(ingestion.input_hash)}</code>",
        f"<tr><th>chunks<td>{len(chunks)}",
        *(_extractor_row(r) for r in run.results),
        f"<tr><th>NLI<td><code>{_e(versions.nli_model)}</code> @ "
        f"<code>{_e(versions.nli_revision[:12])}</code>, {_e(versions.decision_rule)}",
        f"<tr><th>grounding<td>v{versions.grounding}, premise {_e(versions.premise_rule)}, "
        f"sentences v{versions.windows}, chunker v{versions.chunker}",
        "</table>",
        "<p>Full data: <a href=claims.json>claims.json</a>.</p>",
        f"<h2>Status</h2><table><tr><th>extractor{head}<th>total",
        *(
            f"<tr><td><code>{_e(name)}</code>"
            + "".join(f"<td class=num>{n}" for n in row.values())
            + f"<td class=num>{sum(row.values())}"
            for name, row in counts.items()
        ),
        "</table>",
        "<h2>Documents</h2><ol>",
        *(
            f"<li><a href='#d{n}'>{_e(source)}</a> <span class=meta>{len(items)} chunks</span>"
            for n, (source, items) in enumerate(documents.items(), 1)
        ),
        "</ol>" if documents else "</ol><p>No claims.</p>",
    ]
    for n, (source, items) in enumerate(documents.items(), 1):
        out.append(f"<h2 id=d{n}>{_e(source)}</h2>")
        out.extend(_claims_chunk(c, by_chunk.get(c.id, []), failures.get(c.id, [])) for c in items)
    out.append("</html>\n")
    return "\n".join(out)


def _extractor_row(result: ExtractionResult) -> str:
    spec = result.extractor
    settings = [f"prompt v{spec.prompt_version}"]
    if spec.max_tokens is not None:
        settings.append(f"max tokens {spec.max_tokens}")
    if spec.reasoning_effort is not None:
        settings.append(f"effort {_e(spec.reasoning_effort)}")
    if spec.thinking is not None:
        settings.append(f"thinking {'on' if spec.thinking else 'off'}")
    stopped = f", stopped: {result.stopped}" if result.stopped else ""
    return (
        f"<tr><th>extractor<td><code>{_e(spec.model)}</code> ({', '.join(settings)}): "
        f"{result.asked} chunks asked, {result.reused} reused, {len(result.failures)} failed"
        f"{stopped}"
    )


def _claims_chunk(
    chunk: Chunk, claims: list[GroundedClaim], failures: list[ExtractionFailure]
) -> str:
    kept = sum(c.status == "kept" for c in claims)
    rows = "".join(_claim_row(c) for c in claims)
    failed = "".join(
        f"<li>{_e(f.extractor)}: {_e(f.cause)} <span class=meta>{_e(f.detail)}</span>"
        for f in failures
    )
    return (
        f"<details class=chunk id='c-{_e(chunk.id)}'><summary>{_e(chunk.breadcrumb)} "
        f"<span class=meta>{kept} of {len(claims)} kept"
        + (f" · {len(failures)} failed" if failures else "")
        + "</span></summary>"
        + (f"<ul>{failed}</ul>" if failed else "")
        + (
            "<table><tr><th>extractor<th>status<th>claim<th>citation<th>premise"
            f"<th>e / n / c<th>missing{rows}</table>"
            if claims
            else ""
        )
        + f"<details><summary class=meta>chunk text</summary><pre>{_e(chunk.text)}</pre>"
        "</details></details>"
    )


def _claim_row(claim: GroundedClaim) -> str:
    scores = ""
    if claim.nli is not None:
        s = claim.nli
        scores = f"{s.entailment:.2f} / {s.neutral:.2f} / {s.contradiction:.2f}"
        scores += " <span class=over>cut</span>" if s.truncated else ""
    status = _e(claim.status)
    if claim.citation_matches > 1:
        status += f" <span class=meta>({claim.citation_matches} matches)</span>"
    css = "kept" if claim.status == "kept" else "dropped"
    return (
        f"<tr><td class=meta>{_e(claim.claim.extractor)}<td class={css}>{status}"
        f"<td class=claim>{_e(claim.claim.text)}<td>{_e(claim.claim.citation)}"
        f"<td class=meta>{_e(claim.premise or '')}<td class=num>{scores}"
        f"<td>{_e(', '.join(claim.missing))}"
    )


# --- results of an evaluated run: the PR comment block and the HTML report (SCRUM-42) ---------
#
# Every number belongs to one level, one model and one mode (SPEC §1.1): no averages across
# levels, models or modes, and no overall score. Worst sections rank within a level by the
# number of failed items, as the web's results screen does.

MODE_LABEL: dict[str, str] = {
    "none": "no context",
    "retrieved": "retrieved context",
    "gold": "gold context",
}
COMMENT_SECTIONS = 5  # worst sections in the PR comment; the report lists more
REPORT_SECTIONS = 20


def is_failure(r: Result) -> bool:
    """An evaluated answer that surely failed; unclear (L2 without a judge) is not a failure."""
    return r.status == "evaluated" and r.category not in ("success", "unclear")


def _unclear(t: Tally) -> int:
    return t.categories.get("unclear", 0)


def _rate(t: Tally) -> str:
    """ "2/3 (67 %)"; "≥" when unclear answers make the rate a lower bound; "–" when none."""
    if t.evaluated == 0 or t.success_rate is None:
        return "–"
    bound = "≥ " if _unclear(t) else ""
    return f"{t.passed}/{t.evaluated} ({bound}{round(t.success_rate * 100)} %)"


def _columns(results: RunResults) -> list[tuple[str, Mode]]:
    """Model × mode pairs that have results, models in run order, modes in SPEC order."""
    have = {(c.model, c.mode) for c in results.cells if c.tally.results}
    return [
        (m.model, mode) for m in results.models for mode in results.modes if (m.model, mode) in have
    ]


def worst_sections(results: RunResults, limit: int) -> list[tuple[SectionCell, int]]:
    """Sections with failed items, most failed first within a level, highest level first.

    One row per section × level × model × mode; the count is of distinct items with at least
    one failed answer there.
    """
    chunk_of = {i.id: (i.chunk_id, i.level) for i in results.items}
    failed: dict[tuple[str, str, str, str], set[str]] = {}
    for r in results.results:
        if is_failure(r):
            chunk, level = chunk_of[r.item_id]
            failed.setdefault((chunk, level, r.model, r.mode), set()).add(r.item_id)
    rows = [
        (s, len(failed.get((s.chunk_id, s.level, s.model, s.mode), ()))) for s in results.sections
    ]
    rows = [(s, n) for s, n in rows if n > 0]
    rows.sort(
        key=lambda row: (
            -LEVELS.index(row[0].level),
            -row[1],
            row[0].tally.success_rate if row[0].tally.success_rate is not None else 2,
            row[0].breadcrumb,
            row[0].model,
            row[0].mode,
        )
    )
    return rows[:limit]


def _md(text: str) -> str:
    """Text safe in a Markdown table cell: no pipes, line breaks or HTML."""
    return html.escape(" ".join(text.split()).replace("|", "\\|"), quote=False)


_NO_SCORE = {
    "no-baseline": "no main run of the base commit",
    "no-touched-item": "no item to score",
    "failed": "the score step failed",
    "skipped": "the score step was skipped",
}


def _num(x: float, digits: int) -> str:
    """A number with a real minus sign, and no "−0.00"."""
    text = f"{abs(x):.{digits}f}"
    return f"\u2212{text}" if round(x, digits) < 0 and float(text) != 0 else text


def _percentile(score: int) -> str:
    """The score as one sentence (SCORING_PLAN §6.2): a percentile among typical PRs."""
    if score <= 0:
        return "worse than more than 99 % of typical PRs"
    if score >= 100:
        return "better than more than 99 % of typical PRs"
    if score < 50:
        return f"worse than {100 - score} % of typical PRs"
    if score > 50:
        return f"better than {score} % of typical PRs"
    return "a typical PR"


def _calibration(models: Sequence[Mapping[str, Any]]) -> str:
    calibrated = sum(m["mode"] == "calibrated" for m in models)
    return f"{calibrated} of {len(models)} models calibrated" if calibrated else "uncalibrated"


def _mode(model: Mapping[str, Any]) -> str:
    return "calibrated" if model["mode"] == "calibrated" else "uncalibrated"


def _levels(per_level: Mapping[str, float]) -> str:
    return " · ".join(f"{lv} {_num(per_level[lv], 2)}" for lv in sorted(per_level, reverse=True))


def score_headline(score: Mapping[str, Any]) -> str | None:
    """The docs score's first line (SCORING_PLAN §6.3); None when the run has no score to show
    (main runs, not scored yet). `score`: `notinspec.db.reads.run_score`."""
    state = score["state"]
    if state != "scored":
        reason = _NO_SCORE.get(state)
        return f"No docs score: {reason}" if reason else None
    models = score["models"]
    by_name = {m["model"]: m for m in models}
    if score["capped_by"]:
        capped = by_name.get(score["capped_by"], {})
        z = f" (z = {_num(capped['z'], 1)})" if capped.get("z") is not None else ""
        text = f"Docs score {score['score']} / 100: capped, {score['capped_by']} dropped{z}"
    else:
        text = f"Docs score {score['score']} / 100: {_percentile(score['score'])}"
    if score["threshold"] is not None:
        text += f" (fails below {score['threshold']})"
    text += f" · {_calibration(models)}"
    if score["fails"]:
        text = "\u2717 " + text
        if score["warning"]:
            text += " · warn only until the backtest"
    return text


def score_notes(score: Mapping[str, Any]) -> list[str]:
    """The lines below the model rows: removed items and when the score only warns. Without a
    touched item only the removed items (a PR that only deletes docs)."""
    notes = []
    removed = score.get("removed") or 0
    if removed:
        word = "item" if removed == 1 else "items"
        note = f"removed: {removed} {word} (gone with their docs, not scored)"
        if score.get("removed_warning"):
            note += (
                f"; warning: over 20 % of the baseline's {score['baseline_items']} items, "
                "so the score covers much less of the docs"
            )
        notes.append(note)
    if score["state"] == "scored" and score["hard"] is False:
        notes.append("Fewer than 2 models have a z, so the score only warns.")
    return notes


_NOT_SCORED_YET = "No docs score yet: the run is not scored yet"


def score_gate(score: Mapping[str, Any]) -> str | None:
    """What the fail line means for this score now (SCORING_PLAN §6.2): until the backtest a
    score below it only warns. None without a score or a threshold."""
    threshold = score.get("threshold")
    if score["state"] != "scored" or threshold is None:
        return None
    if scoring_groups.WARN_ONLY:
        return (
            f"A score below {threshold} is a warning, not a failed check, until the backtest "
            "of the score is done."
        )
    if score.get("hard") is False:
        return f"A score below {threshold} only warns: fewer than 2 models have a z."
    return f"A score below {threshold} fails the check."


class ScoreTexts(TypedDict):
    headline: str
    notes: list[str]
    gate: str | None


def score_texts(score: Mapping[str, Any]) -> ScoreTexts:
    """The docs score's sentences for the web, the same as the PR comment's (SCORING_PLAN §6.3),
    so the browser writes no score text itself: `headline` (also why there is no score, or that
    it is not scored yet), `notes` below the model rows and `gate` (`score_gate`). `score`:
    `notinspec.db.reads.run_score` of a PR run."""
    return {
        "headline": score_headline(score) or _NOT_SCORED_YET,
        "notes": score_notes(score) if score["state"] in ("scored", "no-touched-item") else [],
        "gate": score_gate(score),
    }


def render_score_comment(score: Mapping[str, Any] | None) -> list[str]:
    """The docs score block at the top of the PR comment's results (SCORING_PLAN §6.3); []
    when there is nothing to show. `score`: `notinspec.db.reads.run_score`."""
    if score is None or (headline := score_headline(score)) is None:
        return []
    if score["state"] != "scored":
        notes = score_notes(score) if score["state"] == "no-touched-item" else []
        return [f"**{_md(headline)}**", *(["", *(_md(n) for n in notes)] if notes else [])]
    rows = []
    width = max(len(m["model"]) for m in score["models"]) if score["models"] else 0
    for m in score["models"]:
        name = m["model"].replace("`", "'").ljust(width)
        if m["z"] is None:
            rows.append(f"{name}  no touched item")
            continue
        rows.append(
            f"{name}  z = {_num(m['z'], 1):>5}   {_levels(m['per_level'])}   "
            f"(A: {m['count_a']} items, B: {m['count_b']})  {_mode(m)}"
        )
    out = [f"**{_md(headline)}**", ""]
    if rows:
        out += ["```text", *rows, "```"]
    notes = score_notes(score)
    if notes:
        out += ["", *(_md(n) for n in notes)]
    return out


def render_results_comment(
    results: RunResults,
    web_url: str,
    findings: Sequence[Mapping[str, Any]] = (),
    score: Mapping[str, Any] | None = None,
) -> str:
    """The PR comment's block for an evaluated run, in place of `NOT_EVALUATED`.

    `web_url`: the run's page, "https://…/#/runs/<id>". `findings`: the run's stored findings
    (`notinspec.db.reads.findings`); only those our team does not have to review first (not
    `low`) are counted, SPEC §6.5. `score`: the run's docs score (`notinspec.db.reads.run_score`),
    shown first; None or a main run shows none.
    """
    lines = ["Evaluation completed.", ""]
    block = render_score_comment(score)
    if block:
        lines += [*block, ""]
    lines += [VERDICT_SLOT, ""]
    columns = _columns(results)
    cells = {(c.level, c.model, c.mode): c.tally for c in results.cells}
    available = [lv for lv in results.levels if lv.availability == "available"]
    if columns and available:
        lines += [
            "| Level | "
            + " | ".join(f"`{_md(m)}` {MODE_LABEL[mode]}" for m, mode in columns)
            + " |",
            "|---|" + "---|" * len(columns),
        ]
        for lv in available:
            row = [
                _rate(t) if (t := cells.get((lv.level, m, mode))) is not None else "–"
                for m, mode in columns
            ]
            lines.append(f"| {lv.level} | " + " | ".join(row) + " |")
        lines += ["", "Passed of evaluated answers, per level, model and mode; never averaged."]
        if any(_unclear(c.tally) for c in results.cells):
            lines.append(
                "≥: some L2 answers are unclear (no LLM judge yet), so the rate is a lower bound."
            )
    else:
        lines.append("No level has evaluated answers yet.")
    off = [lv for lv in results.levels if lv.availability != "available"]
    if off:
        lines += ["", "Not evaluated: " + "; ".join(
            f"{lv.level} ({_md(lv.reason or lv.availability)})" for lv in off
        ) + "."]  # fmt: skip
    for m in results.models:
        if m.state != "done":
            lines += [
                "",
                f"`{_md(m.model)}` {m.state}: {_md(m.reason or '')}. "
                "Its numbers cover only what it answered.",
            ]

    worst = worst_sections(results, COMMENT_SECTIONS)
    if worst:
        lines += ["", "**Worst sections**", ""]
        for s, n in worst:
            link = _section_link(web_url, s)
            item_word = "item" if n == 1 else "items"
            lines.append(
                f"- [{_md(s.breadcrumb)}]({link}): {n} failed {item_word} at {s.level}, "
                f"`{_md(s.model)}` {MODE_LABEL[s.mode]}"
            )

    reported = _reviewed(findings)
    if reported:
        by_check = Counter(str(f["check"]) for f in reported)
        lines += ["", "**Findings in the docs:** " + ", ".join(
            f"{n} {check}" for check, n in sorted(by_check.items())
        ) + "."]  # fmt: skip
    lines += [
        "",
        f"[Results]({web_url}/results) · [HTML report]({_report_url(web_url)})",
    ]
    return "\n".join(lines)


def _section_link(web: str, s: SectionCell) -> str:
    """The web's results at this section's failed items, for its model and mode."""
    query = urlencode({"section": s.chunk_id, "model": s.model, "mode": s.mode})
    return f"{web}/results?{query}"


def _report_url(web_url: str) -> str:
    """https://host/#/runs/<id> → https://host/api/runs/<id>/report.html"""
    base, _, path = web_url.partition("/#/")
    return f"{base}/api/{path}/report.html"


def render_results_report(
    results: RunResults,
    findings: Sequence[Mapping[str, Any]] = (),
    *,
    web_url: str = "",
    score: Mapping[str, Any] | None = None,
    cost: RunCost | None = None,
) -> str:
    """The HTML report of an evaluated run: results per level, worst sections, failed items,
    findings and, when given, what the run cost by role. Like `render_report`: no scripts, no
    external files, every input string escaped.

    `web_url`: the run's page, for the links to sections; "" leaves them relative to the site.
    `score`: the run's docs score (`notinspec.db.reads.run_score`), as in the PR comment.
    """
    web = web_url or f"/#/runs/{quote(results.run_id)}"
    columns = _columns(results)
    cells = {(c.level, c.model, c.mode): c.tally for c in results.cells}
    out = [
        "<!doctype html><html lang=en><meta charset=utf-8>",
        "<meta name=viewport content='width=device-width,initial-scale=1'>",
        f"<title>{_e(results.project)} results · not-in-spec</title><style>{_STYLE}</style>",
        f"<h1>{_e(results.project)} results</h1>",
        f"<p class=meta>run {_e(results.run_id)} · {_e(results.created_at)} · "
        f"notinspec {_e(results.tool_version)} · "
        f"<a href='{_e(web)}/results'>open in not-in-spec</a></p>",
        "<p>Every rate is passed of evaluated answers for one level, one model and one mode. "
        "Levels, models and modes are never averaged; the docs score compares each model only "
        "with its own base.</p>",
        *_score_html(score),
    ]
    for m in results.models:
        if m.state != "done":
            out.append(
                f"<aside><code>{_e(m.model)}</code> {_e(m.state)}: {_e(m.reason or '')}. "
                "Its numbers cover only what it answered.</aside>"
            )

    out.append("<h2>Results per level</h2>")
    if columns:
        head = "".join(
            f"<th>{_e(m)}<br><span class=meta>{MODE_LABEL[mode]}</span>" for m, mode in columns
        )
        out.append(f"<table><tr><th>Level{head}")
        for lv in results.levels:
            if lv.availability != "available":
                out.append(
                    f"<tr><td>{lv.level}<td colspan={len(columns)} class=meta>"
                    f"{_e(lv.availability)}: {_e(lv.reason or '')}"
                )
                continue
            row = "".join(
                f"<td class=num>{_e(_rate(t)) if (t := cells.get((lv.level, m, mode))) else '–'}"
                f"{_e(_extra(t)) if t else ''}"
                for m, mode in columns
            )
            out.append(f"<tr><td>{lv.level}{row}")
        out.append("</table>")
        if any(_unclear(c.tally) for c in results.cells):
            out.append(
                "<p class=meta>≥: some L2 answers are unclear (NLI neutral, no LLM judge yet). "
                "They count as not passed, so the rate is a lower bound.</p>"
            )
    else:
        out.append("<p class=meta>No model has answered yet.</p>")

    worst = worst_sections(results, REPORT_SECTIONS)
    out.append("<h2>Worst sections</h2>")
    if worst:
        out.append(
            "<p class=meta>Sections with failed items: per level (highest first), most failed "
            "items first.</p><table><tr><th>Section<th>Level<th>Model<th>Mode"
            "<th>Failed items<th>Passed"
        )
        for s, n in worst:
            link = _section_link(web, s)
            out.append(
                f"<tr><td><a href='{_e(link)}'>{_e(s.breadcrumb)}</a>"
                f"<div class=meta>{_e(s.source)}</div><td>{s.level}<td><code>{_e(s.model)}</code>"
                f"<td>{MODE_LABEL[s.mode]}<td class='num over'>{n}"
                f"<td class=num>{_e(_rate(s.tally))}"
            )
        out.append("</table>")
    else:
        out.append("<p class=meta>No failed items.</p>")

    out += _failed_items(results, web)
    out += _findings(findings)
    if cost is not None:
        out += _cost(cost)
    out.append("</html>")
    return "\n".join(out) + "\n"


def _score_html(score: Mapping[str, Any] | None) -> list[str]:
    """The docs score section of the report: the PR comment's block as a table."""
    if score is None or (headline := score_headline(score)) is None:
        return []
    out = ["<h2>Docs score</h2>", f"<p><strong>{_e(headline)}</strong></p>"]
    if score["state"] == "no-touched-item":
        return out + [f"<p class=meta>{_e(n)}</p>" for n in score_notes(score)]
    if score["state"] != "scored":
        return out
    levels = sorted({lv for m in score["models"] for lv in m["per_level"]}, reverse=True)
    head = "".join(f"<th>{lv}" for lv in levels)
    out.append(f"<table><tr><th>Model<th>z{head}<th>A items<th>B items<th>Mode")
    for m in score["models"]:
        if m["z"] is None:
            out.append(
                f"<tr><td><code>{_e(m['model'])}</code>"
                f"<td colspan={len(levels) + 4} class=meta>no touched item"
            )
            continue
        cells = "".join(
            f"<td class=num>{_num(m['per_level'][lv], 2) if lv in m['per_level'] else '–'}"
            for lv in levels
        )
        out.append(
            f"<tr><td><code>{_e(m['model'])}</code><td class=num>{_num(m['z'], 1)}{cells}"
            f"<td class=num>{m['count_a']}<td class=num>{m['count_b']}<td>{_mode(m)}"
        )
    out.append("</table>")
    out += [f"<p class=meta>{_e(n)}</p>" for n in score_notes(score)]
    return out


def _extra(t: Tally) -> str:
    parts = []
    if _unclear(t):
        parts.append(f"{_unclear(t)} unclear")
    if t.no_answer:
        parts.append(f"{t.no_answer} no answer")
    if t.not_evaluated:
        parts.append(f"{t.not_evaluated} not evaluated")
    return f" · {', '.join(parts)}" if parts else ""


def _failed_items(results: RunResults, web: str) -> list[str]:
    items = {i.id: i for i in results.items}
    failed = [r for r in results.results if is_failure(r)]
    out = ["<h2>Failed answers</h2>"]
    if not failed:
        return [*out, "<p class=meta>None.</p>"]
    failed.sort(
        key=lambda r: (
            -LEVELS.index(r.level), items[r.item_id].breadcrumb, r.item_id, r.model, r.mode,
            r.paraphrase, r.repeat,
        )
    )  # fmt: skip
    out.append(f"<p class=meta>{len(failed)} answers, highest level first.</p>")
    for r in failed:
        item = items[r.item_id]
        link = f"{web}/results?item={quote(item.id)}"
        answer = "(empty answer)" if r.answer == "" else (r.answer or "")
        out.append(
            f"<details class=chunk><summary>{r.level} · {_e(r.category or '')} · "
            f"<code>{_e(r.model)}</code> {MODE_LABEL[r.mode]} · {_e(item.breadcrumb)}</summary>"
            f"<p>{_e(item.task)}</p><p class=meta>Reference (computed by code)</p>"
            f"<pre>{_e(item.reference)}</pre><p class=meta>Answer</p><pre>{_e(answer)}</pre>"
            f"<p class=meta>{_e(item.source)} · <a href='{_e(link)}'>open the item</a></p>"
            "</details>"
        )
    return out


def _reviewed(findings: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Without `low` findings: the docs author sees those only after our review (SPEC §6.5)."""
    return [f for f in findings if f["confidence"] != "low"]


def _cost(cost: RunCost) -> list[str]:
    note = (
        " A call without a price is not free: the provider did not report a price."
        if cost.unpriced or cost.reused_unpriced
        else ""
    )
    out = ["<h2>Cost of this run</h2>", f"<p>{_e(headline(cost))}.{note}</p>"]
    rows = role_rows(cost)
    if not rows:
        return [*out, "<p class=meta>This run sent no LLM calls.</p>"]
    out.append("<table><tr><th>Role<th>Calls logged<th>Cost")
    out += [f"<tr><td>{_e(role)}<td class=num>{n}<td class=num>{_e(usd)}" for role, n, usd in rows]
    out.append("</table>")
    return out


def _findings(findings: Sequence[Mapping[str, Any]]) -> list[str]:
    out = ["<h2>Findings in the docs</h2>"]
    reported = _reviewed(findings)
    if not reported:
        return [*out, "<p class=meta>No findings for this run.</p>"]
    out.append("<table><tr><th>Check<th>Confidence<th>Subject<th>Message<th>Where")
    for f in reported:
        where = "<br>".join(
            # not `section_id`: it is a hash
            f"{_e(str(e.get('breadcrumb') or e.get('pointer') or e['ref']))}: "
            f"<q>{_e(str(e.get('quote') or e.get('text') or ''))}</q>"
            for e in f.get("evidence", [])
        )
        out.append(
            f"<tr><td>{_e(str(f['check']))}<td>{_e(str(f['confidence']))}"
            f"<td><code>{_e(str(f['subject']))}</code><td>{_e(str(f['message']))}<td>{where}"
        )
    out.append("</table>")
    return out
