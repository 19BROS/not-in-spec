from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError, ProgrammingError

from notinspec import results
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
