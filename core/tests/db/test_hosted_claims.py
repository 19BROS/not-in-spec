"""Which chunks the worker's claim pipeline asks, without a database or a model."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from notinspec.claims import ClaimsRun, ExtractionFailure, ExtractionResult, sample_chunks
from notinspec.claims.model import ExtractorSpec
from notinspec.claims.pipeline import GroundingVersions
from notinspec.config import load_config
from notinspec.db import hosted_claims
from notinspec.db.hosted_claims import HOSTED_SAMPLE_CHUNKS, HostedClaims
from notinspec.ingestion import Ingestion, ingest
from notinspec.section_diff import ChunkState
from notinspec.upload import ClaimsFailed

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


def states(ingestion: Ingestion) -> list[ChunkState]:
    return [ChunkState(c.id, c.section_id, c.content_hash, c.breadcrumb) for c in ingestion.chunks]


def asked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ingestion: Ingestion,
    baseline: list[ChunkState] | None = None,
    **kw: Any,
) -> Any:
    seen: dict[str, Any] = {}

    def run_claims(chunks: Any, *args: Any, sections: Any, **kwargs: Any) -> None:
        seen["chunks"], seen["sections"] = tuple(chunks), tuple(sections)
        raise Asked

    monkeypatch.setattr(hosted_claims, "run_claims", run_claims)
    monkeypatch.setattr(hosted_claims, "baseline_chunks", lambda session, run_id: baseline)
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


def test_a_pr_run_also_asks_the_chunks_it_changed(urllib3, monkeypatch, tmp_path):
    plain = sample_chunks(urllib3.chunks, 80)
    edited = next(c for c in reversed(plain) if c.parts == 1)  # a section of one chunk ...
    outside = next(c for c in urllib3.chunks if c not in plain and c.parts == 1)
    assert outside.section_id != edited.section_id
    # ... in the sample, and one outside it, edited by the PR
    before = [
        replace(s, content_hash="before") if s.chunk_id in {edited.id, outside.id} else s
        for s in states(urllib3)
    ]
    seen = asked(monkeypatch, tmp_path, urllib3, baseline=before)
    assert seen["chunks"] == tuple(c for c in urllib3.chunks if c in plain or c == outside)
    runner = HostedClaims(create_engine("sqlite://"), None, Nli(), tmp_path)  # type: ignore[arg-type]
    assert runner.sampled(urllib3, "run")[1] == 1  # one chunk added because it changed


def test_a_pr_run_without_changes_asks_the_plain_sample(urllib3, monkeypatch, tmp_path):
    seen = asked(monkeypatch, tmp_path, urllib3, baseline=states(urllib3))
    assert seen["chunks"] == tuple(sample_chunks(urllib3.chunks, 80))
    runner = HostedClaims(create_engine("sqlite://"), None, Nli(), tmp_path)  # type: ignore[arg-type]
    assert runner.sampled(urllib3, "run")[1] == 0


def test_without_a_baseline_nothing_is_added(urllib3, monkeypatch, tmp_path):
    asked(monkeypatch, tmp_path, urllib3, baseline=None)
    runner = HostedClaims(create_engine("sqlite://"), None, Nli(), tmp_path)  # type: ignore[arg-type]
    assert runner.sampled(urllib3, "run") == (tuple(sample_chunks(urllib3.chunks, 80)), None)


QWEN = ExtractorSpec("qwen", "qwen-model")
LUNA = ExtractorSpec("luna", "luna-model")


def with_failures(monkeypatch, tmp_path, cause: str, stopped: str | None) -> HostedClaims:
    """A run where luna failed 5 chunks with `cause`; `stopped`: luna stopped too."""

    def run_claims(
        chunks: Any, specs: Any, client: Any, nli: Any, run_id: str, calls: Any, **kwargs: Any
    ) -> ClaimsRun:
        (tmp_path / "calls" / f"{run_id}.jsonl").write_text("{}\n")
        failures = tuple(ExtractionFailure(c.id, "luna", cause, "x") for c in chunks[:5])  # type: ignore[arg-type]
        results = (
            ExtractionResult(QWEN, (), (), (), len(chunks), 0, 0, None, 20),
            ExtractionResult(LUNA, (), failures, (), 3, 0, 0, stopped, 3),  # type: ignore[arg-type]
        )
        versions = GroundingVersions(1, "rule", 1, 1, "fake/nli", "0", "argmax")
        return ClaimsRun(results, (), versions)

    monkeypatch.setattr(hosted_claims, "run_claims", run_claims)
    monkeypatch.setattr(hosted_claims, "baseline_chunks", lambda session, run_id: None)
    engine = create_engine("sqlite://")
    return HostedClaims(engine, None, Nli(), tmp_path / "calls", extractors=(QWEN, LUNA))  # type: ignore[arg-type]


def test_a_stopped_extractor_raises_claims_failed_without_claims_json(
    urllib3, monkeypatch, tmp_path
):
    """#164: an outage; the worker goes on without claims, the raw calls stay with the run."""
    runner = with_failures(monkeypatch, tmp_path, "provider-error", "provider-error")
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(ClaimsFailed) as error:
        runner(urllib3, out, "run", ())
    assert str(error.value).startswith(
        "Claim extraction stopped (luna: 5 of 80 chunks failed (provider-error), stopped)"
    )
    assert sorted(p.name for p in out.iterdir()) == ["llm-calls.jsonl"]


def test_chunks_that_failed_alone_keep_the_claims(urllib3, monkeypatch, tmp_path):
    """A chunk cut off at temperature 0 fails again in every run: it must not cost every later
    run its claims (and L2). claims.json lists it in `failures`."""
    runner = with_failures(monkeypatch, tmp_path, "truncated", None)
    out = tmp_path / "out"
    out.mkdir()
    doc = runner(urllib3, out, "run", ())
    assert [f["cause"] for f in doc["failures"]] == ["truncated"] * 5
    assert sorted(p.name for p in out.iterdir()) == [
        "claims.html",
        "claims.json",
        "llm-calls.jsonl",
    ]


def test_no_allowed_extractor_raises_claims_failed(urllib3, tmp_path):
    runner = HostedClaims(create_engine("sqlite://"), None, Nli(), tmp_path)  # type: ignore[arg-type]
    with pytest.raises(ClaimsFailed, match="allows none of the claim extractors"):
        runner(urllib3, tmp_path, "run", ("some/other-model",))
