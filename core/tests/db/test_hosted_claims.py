"""Which chunks the worker's claim pipeline asks, without a database or a model."""

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from notinspec.claims import sample_chunks
from notinspec.config import load_config
from notinspec.db import hosted_claims
from notinspec.db.hosted_claims import HOSTED_SAMPLE_CHUNKS, HostedClaims
from notinspec.ingestion import Ingestion, ingest

CORE = Path(__file__).parents[2]


@pytest.fixture(scope="module")
def urllib3(tmp_path_factory: pytest.TempPathFactory) -> Ingestion:
    config = load_config(CORE / "examples" / "sphinx" / "urllib3" / "notinspec.yaml")
    return ingest(config, output=tmp_path_factory.mktemp("ingest"))


class Asked(Exception):
    """Stops the run where it would start asking: the test needs only the chunks."""


class Nli:
    def stated_for_run(self, run_id: str, calls: Any) -> None:
        return None


def asked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ingestion: Ingestion, **kw: Any) -> Any:
    seen: dict[str, Any] = {}

    def run_claims(chunks: Any, *args: Any, sections: Any, **kwargs: Any) -> None:
        seen["chunks"], seen["sections"] = tuple(chunks), tuple(sections)
        raise Asked

    monkeypatch.setattr(hosted_claims, "run_claims", run_claims)
    runner = HostedClaims(create_engine("sqlite://"), None, Nli(), tmp_path, **kw)  # type: ignore[arg-type]
    with pytest.raises(Asked):
        runner(ingestion, tmp_path, "run", ())
    return seen


def test_a_hosted_run_asks_claims_for_a_fixed_sample(urllib3, monkeypatch, tmp_path):
    seen = asked(monkeypatch, tmp_path, urllib3)
    assert HOSTED_SAMPLE_CHUNKS == 80
    assert seen["chunks"] == tuple(sample_chunks(urllib3.chunks, 80))
    assert len(seen["chunks"]) == 80 < len(urllib3.chunks)
    assert seen["sections"] == urllib3.chunks  # grounding still sees every section


def test_without_a_sample_every_chunk_is_asked(urllib3, monkeypatch, tmp_path):
    seen = asked(monkeypatch, tmp_path, urllib3, sample=None)
    assert seen["chunks"] == urllib3.chunks
