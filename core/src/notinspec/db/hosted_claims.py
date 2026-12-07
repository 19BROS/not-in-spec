"""The hosted worker's live claim pipeline, using the same core entry points as the CLI."""

import logging
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from notinspec.adapters.canonical import canonical_json
from notinspec.chunking import Chunk
from notinspec.claims import (
    DEFAULT_EXTRACTORS,
    FIIT_WORKERS,
    ClaimsRun,
    ExtractionResult,
    ExtractorSpec,
    run_claims,
    sample_chunks,
)
from notinspec.claims.load import GROUNDED_SCHEMA_VERSION
from notinspec.claims.store import JsonlCallLog, LlmCall
from notinspec.db.baseline import baseline_chunks
from notinspec.db.stores import DbCallLog, DbClaimStore
from notinspec.ingestion import Ingestion
from notinspec.jev import NliSource
from notinspec.nli import NliModel, nli_reuse
from notinspec.report import claim_counts, render_claims
from notinspec.runner import ModelClient
from notinspec.section_diff import ChunkState, changed_chunk_ids
from notinspec.upload import ClaimsFailed

log = logging.getLogger(__name__)

# Prose chunks a hosted run asks claims for: a fixed sample (`sample_chunks`), as the live demo
# profile needs (SPEC §18: ~8 chunks per minute of claims on the VM, ~80 for 10 min). A random
# project can be large: Django has 7,933 chunks with prose, 2,279 requests per extractor
# (urllib3: 116). L2 asks a few questions per level, so a sample is enough for it. A PR run
# also asks the chunks of the sections it changed since its baseline (`changed_chunk_ids`).
HOSTED_SAMPLE_CHUNKS = 80


class HostedCallLog:
    def __init__(self, engine: Engine, path: Path) -> None:
        self.database = DbCallLog(engine)
        self.file = JsonlCallLog(path)

    def append(self, call: LlmCall) -> None:
        # The durable append-only journal survives a failed database write or run.
        self.file.append(call)
        self.database.append(call)


class HostedClaims:
    def __init__(
        self,
        engine: Engine,
        client: ModelClient,
        nli: NliSource,
        log_dir: Path,
        extractors: tuple[ExtractorSpec, ...] = DEFAULT_EXTRACTORS,
        sample: int | None = HOSTED_SAMPLE_CHUNKS,
    ) -> None:
        self.engine, self.client, self.nli = engine, client, nli
        self.log_dir = log_dir
        # tests pass the extractors of their recordings; the worker keeps the defaults
        self.extractors = extractors
        self.sample = sample  # None: every chunk

    def __call__(
        self, ingestion: Ingestion, out: Path, run_id: str, allowed_models: tuple[str, ...]
    ) -> dict[str, Any]:
        specs = tuple(s for s in self.extractors if not allowed_models or s.model in allowed_models)
        if not specs:
            raise ClaimsFailed(
                "The project allows none of the claim extractors ("
                + ", ".join(s.model for s in self.extractors)
                + "), so this run has no claims"
            )
        if skipped := [s.model for s in self.extractors if s not in specs]:
            # e.g. a project registered before Haiku replaced gemma (2026-12-03)
            log.warning(
                "run %s: extractors not in the project's allowed models, skipped: %s",
                run_id,
                ", ".join(skipped),
            )
        self.log_dir.mkdir(parents=True, exist_ok=True)
        journal = self.log_dir / f"{run_id}.jsonl"
        calls = HostedCallLog(self.engine, journal)
        # grounding's model (jev: `stated`); jev's calls go to the same journal and table
        nli = self.nli.stated_for_run(run_id, calls)
        chunks, changed = self.sampled(ingestion, run_id)
        try:
            result = run_claims(
                chunks,
                specs,
                self.client,
                nli,
                run_id,
                calls,
                sections=ingestion.chunks,
                inventory=ingestion.inventory,
                project=ingestion.project,
                store=DbClaimStore(self.engine),
                workers=FIIT_WORKERS,
            )
        finally:
            # the run's raw calls, also when the claims failed (#164)
            if journal.is_file():
                shutil.copyfile(journal, out / "llm-calls.jsonl")
        if any(r.stopped for r in result.results):
            # #164: an extractor stopped (outage, budget, model gone), so a large part of its
            # chunks is missing. The run goes on without claims (no half set for L2 and K5a);
            # the answered chunks are stored and the next run asks only for the rest. A chunk
            # that failed alone (cut off, malformed) is only listed in `failures`: it tends to
            # fail again in every run, which must not cost every later run its claims.
            incomplete = [r for r in result.results if r.failures]
            raise ClaimsFailed(
                "Claim extraction stopped ("
                + "; ".join(_failed(r, len(chunks)) for r in incomplete)
                + "), so this run has no claims. The answered chunks are kept for the next run"
            )
        doc = {
            "schema_version": GROUNDED_SCHEMA_VERSION,
            "project": ingestion.project,
            "input_hash": ingestion.input_hash,
            "sources": [],
            "sample_chunks": self.sample,
            # chunks asked beyond the sample because the PR changed their section; None: no
            # sample, or no baseline (not a PR run, or no main run of its base commit yet)
            "sample_changed": changed,
            "chunks": len(chunks),
            "extractors": [r.extractor for r in result.results],
            "versions": result.versions,
            "counts": claim_counts(result),
            "claims": result.claims,
            "failures": [f for r in result.results for f in r.failures],
            "problems": [p for r in result.results for p in r.problems],
        }
        (out / "claims.json").write_bytes(canonical_json(doc, pretty=True))
        (out / "claims.html").write_text(render_claims(ingestion, chunks, result), encoding="utf-8")
        import json

        # not in claims.json: how much this run recomputed, for the `claims` step (SCRUM-105)
        return dict(json.loads(canonical_json(doc))) | {"reuse": claims_reuse(result, nli)}

    def sampled(self, ingestion: Ingestion, run_id: str) -> tuple[tuple[Chunk, ...], int | None]:
        """The chunks to ask and how many of them the PR's changes added to the sample."""
        if self.sample is None:
            return ingestion.chunks, None
        plain = sample_chunks(ingestion.chunks, self.sample)
        with Session(self.engine) as session:
            before = baseline_chunks(session, run_id)
        if before is None:
            return tuple(plain), None
        after = [
            ChunkState(c.id, c.section_id, c.content_hash, c.breadcrumb) for c in ingestion.chunks
        ]
        chunks = sample_chunks(ingestion.chunks, self.sample, changed_chunk_ids(before, after))
        return tuple(chunks), len(chunks) - len(plain)


def _failed(result: ExtractionResult, chunks: int) -> str:
    """`qwen: 40 of 80 chunks failed (provider-error), stopped`."""
    causes = sorted({f.cause for f in result.failures})
    text = f"{result.extractor.name}: {len(result.failures)} of {chunks} chunks failed"
    text += f" ({', '.join(causes)})"
    return text + (", stopped" if result.stopped else "")


def claims_reuse(result: ClaimsRun, nli: NliModel) -> dict[str, int | None]:
    """Chunks asked vs. reused (the extractor that asked most, the one that reused least) and
    NLI pairs scored vs. reused (None: the NLI is not cached)."""
    asked = [r.asked for r in result.results]
    reused = [r.reused for r in result.results]
    scores = nli_reuse(nli)
    return {
        "chunks_new": max(asked, default=0),
        "chunks_reused": min(reused, default=0),
        "nli_new": scores[0] if scores else None,
        "nli_reused": scores[1] if scores else None,
    }
