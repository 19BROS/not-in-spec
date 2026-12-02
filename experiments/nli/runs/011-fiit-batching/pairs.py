"""Exact NLI pairs of a run (from its store, no LLM, no NLI model) and per-chunk rates.

usage: python pairs.py CONFIG OUT_DIR
"""

import sys
import tempfile
from pathlib import Path

from notinspec.claims import (
    DEFAULT_EXTRACTORS,
    JsonlClaimStore,
    MemoryCallLog,
    extract_claims,
    ground_claims,
)
from notinspec.config import load_config
from notinspec.ingestion import ingest
from notinspec.nli import NliScores
from notinspec.runner import ModelClient


class Counting:
    model_id, revision = "count", "0"

    def __init__(self) -> None:
        self.pairs: set[tuple[str, str]] = set()

    def score(self, pairs):  # type: ignore[no-untyped-def]
        self.pairs.update(pairs)
        return [NliScores(1.0, 0.0, 0.0) for _ in pairs]


class Never:
    def complete(self, request):  # type: ignore[no-untyped-def]
        raise RuntimeError("everything should be stored")


ing = ingest(load_config(Path(sys.argv[1])), output=Path(tempfile.mkdtemp()))
store = JsonlClaimStore(Path(sys.argv[2]) / "claims-store.jsonl")
results = [
    extract_claims(
        ing.chunks, s, ModelClient(Never(), max_attempts=1), "x", MemoryCallLog(), store=store
    )  # fmt: skip
    for s in DEFAULT_EXTRACTORS
]
asked = {c.chunk_id for r in results for c in r.claims}
assert not any(r.failures for r in results), [r.failures[:2] for r in results]
nli = Counting()
ground_claims(results, ing.chunks, ing.inventory, nli, project=ing.project)
prose = sum(1 for _ in ing.chunks) - results[0].without_prose
claims = sum(len(r.claims) for r in results)
pairs = len(nli.pairs)
print(f"prose chunks {prose}, claims {claims}, NLI pairs {pairs}, per chunk {pairs / prose:.1f}")
