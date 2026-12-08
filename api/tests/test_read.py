from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError, ProgrammingError

from notinspec import results
from notinspec.cost import EMPTY, RoleCost, RunCost
from notinspec.db.results import RunNotStarted
from notinspec_api import database, read
from notinspec_api.main import app

SAMPLE = Path(__file__).parents[2] / "web" / "src" / "fixtures" / "run-results.sample.json"


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def serve(load: read.Loader) -> None:
    app.dependency_overrides[read.loader] = lambda: load


def test_results_are_the_contract_json(client: TestClient) -> None:
    sample = results.loads(SAMPLE.read_bytes())
    asked: list[str] = []

    def load(run_id: str) -> results.RunResults:
        asked.append(run_id)
        return sample

    serve(load)
    response = client.get(f"/runs/{sample.run_id}/results")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert asked == [sample.run_id]
    delivered = results.loads(response.content)
    assert delivered.cells == sample.cells
    assert delivered.sections == sample.sections
    assert [r.key for r in delivered.results] == [r.key for r in sample.results]
    for stored, shown in zip(sample.results, delivered.results, strict=True):
        if stored.passed is False and stored.category != "unclear":
            diagnosis = shown.detail["diagnosis"]
            assert diagnosis["code"] and diagnosis["explanation"]
            remaining = {key: value for key, value in shown.detail.items() if key != "diagnosis"}
            assert replace(shown, detail=remaining) == stored
        else:
            assert shown == stored

    invalid = next(r for r in delivered.results if r.category == "invalid-format")
    assert invalid.detail["diagnosis"] == {
        "code": "invalid-answer-format",
        "explanation": "The answer could not be read in the expected format.",
    }


def test_unknown_run_is_404(client: TestClient) -> None:
    def load(run_id: str) -> results.RunResults:
        raise LookupError(run_id)

    serve(load)
    assert client.get("/runs/nope/results").status_code == 404


def test_run_without_results_yet_is_404(client: TestClient) -> None:
    def load(run_id: str) -> results.RunResults:
        raise RunNotStarted(f"run {run_id} has no results yet")

    serve(load)
    response = client.get("/runs/r1/results")
    assert (response.status_code, response.json()["detail"]) == (404, "the run has no results yet")


def test_database_down_is_503(client: TestClient) -> None:
    def load(run_id: str) -> results.RunResults:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    serve(load)
    assert client.get("/runs/r1/results").status_code == 503


def test_without_database_url_is_503(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database.shared_engine.cache_clear()
    assert client.get("/runs/r1/results").status_code == 503


def test_a_broken_run_is_a_500_not_a_404() -> None:
    """Stored data that breaks the contract is a bug to log, not "no results yet"."""

    def load(run_id: str) -> results.RunResults:
        raise ValueError("level L0 is available but has no items")

    serve(load)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/runs/r1/results").status_code == 500
    app.dependency_overrides.clear()


def test_a_missing_migration_is_a_500_not_a_503() -> None:
    def load(run_id: str) -> results.RunResults:
        raise ProgrammingError("SELECT modes FROM run", {}, Exception("column does not exist"))

    serve(load)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/runs/r1/results").status_code == 500
    app.dependency_overrides.clear()


@pytest.mark.parametrize("run_id", ["a b", "x" * 201])
def test_bad_run_id_is_422(client: TestClient, run_id: str) -> None:
    serve(lambda _: pytest.fail("not loaded"))
    assert client.get(f"/runs/{run_id}/results").status_code == 422


@pytest.fixture
def db(client: TestClient) -> object:
    """A stand-in engine: the reads below are replaced, so it is never used."""
    marker = object()
    app.dependency_overrides[read.engine] = lambda: marker
    return marker


def test_run_list(client: TestClient, db: object, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = [
        {
            "id": "r1", "project": "lib", "created_at": "2026-12-01T10:00:00+00:00",
            "commit": "", "trigger": "cli", "status": "done", "verdict": None, "error": None,
            "document": True, "results": True, "counts": {"files": 3},
        }
    ]  # fmt: skip
    monkeypatch.setattr(read.reads, "runs", lambda engine: listed if engine is db else [])
    assert client.get("/runs").json() == listed


def test_run_document(client: TestClient, db: object, monkeypatch: pytest.MonkeyPatch) -> None:
    documents = {"r1": b'{"id": "r1"}'}
    monkeypatch.setattr(read.reads, "run_document", lambda engine, run_id: documents.get(run_id))
    response = client.get("/runs/r1/run.json")
    assert (response.status_code, response.content) == (200, documents["r1"])
    assert response.headers["content-type"] == "application/json"
    assert client.get("/runs/r2/run.json").status_code == 404
    assert client.get("/runs/a b/run.json").status_code == 422


def test_run_findings(client: TestClient, db: object, monkeypatch: pytest.MonkeyPatch) -> None:
    found = [
        {
            "key": "k", "check": "K2", "kind": "type-mismatch", "subject": "lib.f",
            "message": "m", "confidence": "medium", "evidence": [], "nli": [], "versions": {},
        }
    ]  # fmt: skip
    by_run = {"r1": found, "r2": []}
    monkeypatch.setattr(
        read.reads, "findings", lambda engine, run_id: by_run.get(run_id) if engine is db else None
    )
    assert client.get("/runs/r1/findings").json() == found
    assert client.get("/runs/r2/findings").json() == []  # checks found nothing
    assert client.get("/runs/r3/findings").status_code == 404
    assert client.get("/runs/a b/findings").status_code == 422


def test_run_cost(client: TestClient, db: object, monkeypatch: pytest.MonkeyPatch) -> None:
    found = RunCost((RoleCost("decision", 2, Decimal("0.031"), 0),), 120, Decimal("0.012"), 3)
    by_run = {"r1": found, "r2": EMPTY}
    monkeypatch.setattr(
        read.reads, "run_cost", lambda engine, run_id: by_run.get(run_id) if engine is db else None
    )
    assert client.get("/runs/r1/cost").json() == {
        "headline": "$0.031 (120 answers reused)",
        "cost_usd": 0.031, "calls": 2, "unpriced": 0, "reused": 120, "saved_usd": 0.012,
        "reused_unpriced": 3, "saved_text": "$0.012 + 3 without a price",
        "roles": [
            {"role": "decision", "calls": 2, "cost_usd": 0.031, "unpriced": 0,
             "cost_text": "$0.031"}
        ],
    }  # fmt: skip
    assert client.get("/runs/r2/cost").json()["roles"] == []  # sent nothing
    assert client.get("/runs/r3/cost").status_code == 404
    assert client.get("/runs/a b/cost").status_code == 422


def test_reads_with_the_database_down(
    client: TestClient, db: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*args: object) -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(read.reads, "runs", down)
    monkeypatch.setattr(read.reads, "run_document", down)
    monkeypatch.setattr(read.reads, "findings", down)
    monkeypatch.setattr(read.reads, "run_cost", down)
    assert client.get("/runs").status_code == 503
    assert client.get("/runs/r1/cost").status_code == 503
    assert client.get("/runs/r1/findings").status_code == 503
    assert client.get("/runs/r1/run.json").status_code == 503


def test_run_report(client: TestClient, db: object, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = results.loads(SAMPLE.read_bytes())
    serve(lambda run_id: sample if run_id == sample.run_id else _missing(run_id))
    monkeypatch.setattr(read.reads, "findings", lambda engine, run_id: [])
    no_baseline = {"state": "no-baseline"}
    monkeypatch.setattr(read.reads, "run_score", lambda engine, run_id: no_baseline)
    monkeypatch.setattr(read.reads, "run_cost", lambda engine, run_id: EMPTY)
    response = client.get(f"/runs/{sample.run_id}/report.html")
    assert response.status_code == 200
    assert "Cost of this run" in response.text
    assert response.headers["content-type"].startswith("text/html")
    assert f"<h1>{sample.project} results</h1>" in response.text
    assert "No docs score: no main run of the base commit" in response.text
    # text of any docs on our origin: no script may run
    policy = response.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src" not in policy
    assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get("/runs/nope/report.html").status_code == 404
    assert client.get("/runs/a b/report.html").status_code == 422


def _missing(run_id: str) -> results.RunResults:
    raise LookupError(run_id)


def test_score_history(client: TestClient, db: object, monkeypatch: pytest.MonkeyPatch) -> None:
    # the shape of reads.score_history (#226): TypedDicts, `at` already an ISO string
    main = {
        "run_id": "r1", "commit_sha": "a" * 40, "at": "2026-12-08T10:00:00+00:00",
        "trigger": "push", "kind": "main-step", "index": {"model-a": 100.0},
        "index_combined": 100.0, "z": None, "score": None, "cusum": None, "cusum_alert": False,
    }  # fmt: skip
    pr = main | {
        "run_id": "r2", "commit_sha": None, "trigger": "pull_request", "kind": "pr", "index": {},
        "index_combined": None, "z": -2.1, "score": 2, "cusum": -1.6,
    }  # fmt: skip
    model = {"model": "model-a", "state": "calibrating", "steps": 3, "m": None, "s": None}
    history = {"project": "lib", "calibration": "off", "models": [model], "points": [main, pr]}
    asked: list[str] = []

    def score_history(engine: object, slug: str) -> dict[str, object] | None:
        asked.append(slug)
        return history if engine is db and slug == "lib" else None

    # raising=False: until #226 adds reads.score_history
    monkeypatch.setattr(read.reads, "score_history", score_history, raising=False)
    assert client.get("/projects/lib/score-history").json() == history
    assert client.get("/projects/other/score-history").status_code == 404
    assert client.get("/projects/a%3Eb/score-history").status_code == 422
    assert asked == ["lib", "other"]

    def down(*args: object) -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(read.reads, "score_history", down)
    assert client.get("/projects/lib/score-history").status_code == 503
