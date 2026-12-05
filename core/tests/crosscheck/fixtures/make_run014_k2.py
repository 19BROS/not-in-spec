"""Builds the run014-k2-* fixtures: K2 with `JevNli` on run 014's 1 814 claim–fact pairs.

Run 014 B (`experiments/nli/runs/014-larger-eval`, on `main`) ran the core's K2 on run 011's
claims of urllib3, hydra-zen and trio (a sample of 40 chunks) and labelled every pair a model
flagged (Claude, blind: `labels/k2.json`, `labels/k2extra.json`). It asked jev on
`/v1/decisions`, so its answers are not the core's request: `record` asks jev again through
`JevNli` on `/v1/systemone` with the run's call log, `build` turns that log into recordings.

    uv run python core/tests/crosscheck/fixtures/make_run014_k2.py record <run 011> <log>
    uv run python core/tests/crosscheck/fixtures/make_run014_k2.py build <run 011> <run 014> <log>

`<run 011>` is `experiments/nli/runs/011-fiit-batching`, `<run 014>` the run 014 folder.
`record` calls the real jev (FIIT_API_KEY; about 3 450 requests, about 0.06 $) and appends to
`<log>`, a JSONL call log; it never runs in tests or CI. The fixtures are gzipped JSON: the
kept claims K2 pairs with a fact (as `claims.json` rows) and the recordings, about 3 MB as
plain text.
"""

import gzip
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from notinspec.chunking import Chunk
from notinspec.claims import GroundedClaim
from notinspec.claims.load import grounded_claim
from notinspec.claims.store import JsonlCallLog
from notinspec.config import load_config
from notinspec.crosscheck import check_claims_against_signatures
from notinspec.crosscheck.k5a import claim_ref
from notinspec.ingestion import ingest
from notinspec.inventory import Inventory, build_inventory
from notinspec.jev import Budget, JevClient, JevNli
from notinspec.jev.recorded import from_call_log
from notinspec.nli import ARGMAX, NliScores

HERE = Path(__file__).parent
EXAMPLES = HERE.parents[2] / "examples" / "sphinx"
PROJECTS = {"urllib3": "urllib3", "hydra-zen": "hydra-zen", "trio": "trio-sample-40"}
SOURCE = "JevNli (V0) on run 014's K2 pairs (2026-12-04), /v1/systemone"
CAP_USD = 0.08


def project(name: str) -> tuple[list[Chunk], Inventory]:
    config = load_config(EXAMPLES / name / "notinspec.yaml")
    chunks = list(ingest(config, output=Path(tempfile.mkdtemp())).chunks)
    return chunks, build_inventory(chunks).inventory


def rows(run011: Path, name: str) -> list[dict[str, Any]]:
    data = json.loads((run011 / PROJECTS[name] / "claims.json").read_text(encoding="utf-8"))
    claims: list[dict[str, Any]] = data["claims"]
    return claims


class _Pairs:
    """Collects the pairs K2 asks about; says neutral to all of them."""

    model_id, revision, decision_rule = "pairs", "none", ARGMAX

    def __init__(self) -> None:
        self.pairs: list[tuple[str, str]] = []

    def score(self, pairs: list[tuple[str, str]]) -> list[NliScores]:
        self.pairs += pairs
        return [NliScores(0.0, 1.0, 0.0)] * len(pairs)


def record(run011: Path, log: Path) -> None:
    budget = Budget(CAP_USD)
    client = JevClient.from_env()
    for name in PROJECTS:
        chunks, inventory = project(name)
        claims = [grounded_claim(r) for r in rows(run011, name)]
        nli = JevNli(client, run_id=f"run014-k2-{name}", calls=JsonlCallLog(log), budget=budget)
        result = check_claims_against_signatures(claims, chunks, inventory, nli)
        print(f"{name}: {len(result.pairs)} pairs, {budget.spent_usd:.4f} $", flush=True)


def build(run011: Path, run014: Path, log: Path) -> None:
    kept: dict[str, list[dict[str, Any]]] = {}
    for name in PROJECTS:
        chunks, inventory = project(name)
        all_rows = rows(run011, name)
        claims: list[GroundedClaim] = [grounded_claim(r) for r in all_rows]
        result = check_claims_against_signatures(claims, chunks, inventory, _Pairs())
        paired = {p.claim for p in result.pairs}
        kept[name] = [r for r, c in zip(all_rows, claims, strict=True) if claim_ref(c) in paired]
    _gzip(HERE / "run014-k2-claims.json.gz", kept)
    _gzip(HERE / "run014-k2-jev.json.gz", from_call_log(log, SOURCE))
    labels: dict[str, str] = {}
    for part in ("k2", "k2extra"):
        path = run014 / "labels" / f"{part}.json"
        labels |= json.loads(path.read_text(encoding="utf-8"))["labels"]
    meta = {
        "source": "experiments/nli/runs/014-larger-eval/labels/k2.json and k2extra.json",
        "labeller": "Claude (claude-opus-5-5), blind to model outputs, 2026-12-03",
        "key": "sha256('<claim ref>\\x1f<fact ref>')[:10]",
        "question": "Is this a real contradiction between the docs claim and the signature "
        "fact (an error in the docs)? yes / no / borderline",
    }
    out = {"_meta": meta, "labels": dict(sorted(labels.items()))}
    (HERE / "run014-k2-labels.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print({k: len(v) for k, v in kept.items()}, f"{len(labels)} labels")


def _gzip(path: Path, value: object) -> None:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=0)
    path.write_bytes(gzip.compress(text.encode(), mtime=0))


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    if command == "record":
        record(Path(args[0]), Path(args[1]))
    else:
        build(Path(args[0]), Path(args[1]), Path(args[2]))
