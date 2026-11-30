from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from notinspec import results
from notinspec_api import read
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
    assert response.content == SAMPLE.read_bytes()  # what the web's fixture is


def test_unknown_run_is_404(client: TestClient) -> None:
    def load(run_id: str) -> results.RunResults:
        raise LookupError(run_id)

    serve(load)
    assert client.get("/runs/nope/results").status_code == 404


def test_run_without_results_yet_is_404(client: TestClient) -> None:
    def load(run_id: str) -> results.RunResults:
        raise ValueError("modes must be non-empty and unique")  # what load() gives such a run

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
    read._engine.cache_clear()
    assert client.get("/runs/r1/results").status_code == 503


@pytest.mark.parametrize("run_id", ["a b", "x" * 201])
def test_bad_run_id_is_422(client: TestClient, run_id: str) -> None:
    serve(lambda _: pytest.fail("not loaded"))
    assert client.get(f"/runs/{run_id}/results").status_code == 422
