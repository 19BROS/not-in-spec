"""K2 on jev (`JevNli`, V0) with the narrower-class check: run 014's 1 814 claim–fact pairs of
urllib3, hydra-zen and trio, on jev's answers recorded through the core (`make_run014_k2.py`),
against run 014's blind labels of every pair a model flagged (SPEC §6.5, SCRUM-102)."""

import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from notinspec.claims.load import grounded_claim
from notinspec.claims.store import MemoryCallLog
from notinspec.config import load_config
from notinspec.crosscheck import K2Result, check_claims_against_signatures
from notinspec.ingestion import ingest
from notinspec.inventory import build_inventory
from notinspec.jev import Budget, JevNli, RecordedJev

FIXTURES = Path(__file__).parent / "fixtures"
EXAMPLES = Path(__file__).parents[2] / "examples" / "sphinx"


def _gunzip(name: str) -> Any:
    return json.loads(gzip.decompress((FIXTURES / name).read_bytes()))


def _rid(claim: str, fact: str) -> str:
    """Run 014's pair ID (`sheets.rid`)."""
    return hashlib.sha256(f"{claim}\x1f{fact}".encode()).hexdigest()[:10]


@pytest.fixture(scope="module")
def results(tmp_path_factory: pytest.TempPathFactory) -> dict[str, K2Result]:
    claims: dict[str, list[dict[str, Any]]] = _gunzip("run014-k2-claims.json.gz")
    recorded = RecordedJev(_gunzip("run014-k2-jev.json.gz"))
    out = {}
    for project, rows in claims.items():
        config = load_config(EXAMPLES / project / "notinspec.yaml")
        chunks = list(ingest(config, output=tmp_path_factory.mktemp(project)).chunks)
        inventory = build_inventory(chunks).inventory
        nli = JevNli(recorded.client(), run_id="r", calls=MemoryCallLog(), budget=Budget(1.0))
        grounded = [grounded_claim(r) for r in rows]
        out[project] = check_claims_against_signatures(grounded, chunks, inventory, nli)
    return out


def test_k2_on_jev_with_the_code_check(results: dict[str, K2Result]) -> None:
    """Run 014 (jev on `/v1/decisions`): 8 true, 17 borderline, 24 false flags. Recorded again
    on `/v1/systemone`, 3 near-tie pairs come out the other way (V0's argmax between neutral
    and contradiction, within 0.09): one true pair of `copy_with_mapped_groups(store_name)` is
    no longer flagged, and two false ones are (three claims)."""
    labels = json.loads((FIXTURES / "run014-k2-labels.json").read_text(encoding="utf-8"))
    gold: dict[str, str] = labels["labels"]
    assert {p: len(r.pairs) for p, r in results.items()} == {
        "urllib3": 990, "hydra-zen": 807, "trio": 17,
    }  # fmt: skip
    flagged: Counter[tuple[str, str]] = Counter()
    for result in results.values():
        for p in result.pairs:
            label = gold.get(_rid(p.claim, p.fact), "unlabelled")
            flagged[("nli", label)] += p.contradiction
            flagged[("code", label)] += bool(p.narrower)
            flagged[("either", label)] += p.contradiction or bool(p.narrower)
    assert flagged[("either", "unlabelled")] == 0  # every flagged pair has a label
    assert (flagged[("either", "yes")], flagged[("either", "borderline")]) == (7, 17)
    assert flagged[("either", "no")] == 27
    assert (flagged[("nli", "yes")], flagged[("nli", "no")]) == (5, 24)
    assert (flagged[("code", "yes")], flagged[("code", "no")]) == (2, 3)  # as in run 014


def test_findings_and_versions(results: dict[str, K2Result]) -> None:
    kinds = Counter(f.kind for r in results.values() for f in r.findings)
    assert kinds == {"contradiction": 27, "narrower-class": 4}
    (dropped,) = [
        f for f in results["urllib3"].findings if f.subject.endswith("is_connection_dropped")
    ]
    assert dropped.kind == "narrower-class"  # jev: neutral both ways (runs 013–014)
    versions = dict(results["urllib3"].versions.pairs())
    assert versions["nli_model"] == "jev-openrouter/nli-v0"
    assert versions["nli_revision"] == "typesafe/jev-1.14-20261014"
    assert (versions["decision_rule"], versions["class_rule"]) == ("argmax", "states-class")
