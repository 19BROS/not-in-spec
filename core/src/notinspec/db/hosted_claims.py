"""The hosted worker's live claim pipeline, using the same core entry points as the CLI."""

import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from notinspec.adapters.canonical import canonical_json
from notinspec.claims import DEFAULT_EXTRACTORS, FIIT_WORKERS, ClaimsRun, run_claims
from notinspec.claims.load import GROUNDED_SCHEMA_VERSION
from notinspec.claims.store import JsonlCallLog, LlmCall
from notinspec.db.stores import DbCallLog, DbClaimStore
from notinspec.ingestion import Ingestion
from notinspec.jev import NliSource
from notinspec.nli import NliModel, nli_reuse
from notinspec.report import claim_counts, render_claims
from notinspec.runner import ModelClient


class HostedCallLog:
    def __init__(self, engine: Engine, path: Path) -> None:
        self.database = DbCallLog(engine)
        self.file = JsonlCallLog(path)

    def append(self, call: LlmCall) -> None:
        # The durable append-only journal survives a failed database write or run.
        self.file.append(call)
        self.database.append(call)


class HostedClaims:
    def __init__(self, engine: Engine, client: ModelClient, nli: NliSource, log_dir: Path) -> None:
        self.engine, self.client, self.nli = engine, client, nli
        self.log_dir = log_dir

    def __call__(
        self, ingestion: Ingestion, out: Path, run_id: str, allowed_models: tuple[str, ...]
    ) -> dict[str, Any]:
        specs = tuple(
            s for s in DEFAULT_EXTRACTORS if not allowed_models or s.model in allowed_models
        )
        if not specs:
            raise RuntimeError("project allows none of the configured free FIIT extractors")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        journal = self.log_dir / f"{run_id}.jsonl"
        calls = HostedCallLog(self.engine, journal)
        nli = self.nli.for_run(run_id, calls)  # jev's calls go to the same journal and table
        result = run_claims(
            ingestion.chunks,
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
        doc = {
            "schema_version": GROUNDED_SCHEMA_VERSION,
            "project": ingestion.project,
            "input_hash": ingestion.input_hash,
            "sources": [],
            "chunks": len(ingestion.chunks),
            "extractors": [r.extractor for r in result.results],
            "versions": result.versions,
            "counts": claim_counts(result),
            "claims": result.claims,
            "failures": [f for r in result.results for f in r.failures],
            "problems": [p for r in result.results for p in r.problems],
        }
        (out / "claims.json").write_bytes(canonical_json(doc, pretty=True))
        (out / "claims.html").write_text(
            render_claims(ingestion, ingestion.chunks, result), encoding="utf-8"
        )
        if journal.is_file():
            shutil.copyfile(journal, out / "llm-calls.jsonl")
        if any(r.failures for r in result.results):
            raise RuntimeError(
                "claim extraction was incomplete; raw calls and completed answers kept"
            )
        import json

        # not in claims.json: how much this run recomputed, for the `claims` step (SCRUM-105)
        return dict(json.loads(canonical_json(doc))) | {"reuse": claims_reuse(result, nli)}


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
