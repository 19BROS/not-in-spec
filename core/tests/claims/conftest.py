"""Shared inputs for the claim extractor tests.

The recordings in fixtures/ are real answers of the FIIT extractors that were the defaults until
2026-12-03 (qwen3.8-flash-next and gemma4-26b-a4b-hpc, thinking off, 8192 tokens, prompt v2,
batched), recorded with `RecordingProvider` on 2026-11-28:

- `fiit-fixturelib-guide.json`: the `guide` page of the Sphinx fixture project
  (`core/tests/fixtures/sphinx/xml-napoleon`, project `fixturelib`), 8 prose chunks in two
  requests of 4 per extractor.
- `fiit-urllib3-demo.json`: 4 chunks of the urllib3 demo pages (`Utilities > Retry`, the chunk
  Groq's qwen cut off at 2048 tokens in run 008, #42; `Retry.sleep()`, `Timeout.read_timeout`
  and User Guide > Using Timeouts), in 2 requests per extractor. The request of the reference
  page was recorded again on 2026-12-02, when batches started to follow the docs order.

`URLLIB3_CHUNKS` and `fiit_chunks` list the chunks in another order on purpose: the batches
(and so the recordings) do not depend on it.

The Groq recordings (prompt v1, until 2026-11-21) were removed with prompt v2: a recording
replays only the prompt it was made with.
"""

import shutil
from pathlib import Path

import pytest

from notinspec.chunking import Chunk
from notinspec.config import load_config
from notinspec.ingestion import ingest
from notinspec.runner import Limiters, ProviderConfig

CORE = Path(__file__).parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
GUIDE_RECORDING = FIXTURES / "fiit-fixturelib-guide.json"
URLLIB3_RECORDING = FIXTURES / "fiit-urllib3-demo.json"
URLLIB3_CHUNKS = ("567cff0c95e2e342", "0f1fe6bd0dcdec3d", "00fb7285ec99b133")
RETRY_CHUNK = "dab80b5788c33002"  # urllib3 > Utilities > Retry


@pytest.fixture(autouse=True)
def limiter_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replaying Groq's recorded token usage exercises pacing without real sleeps."""
    now = 0.0
    make_limiters = ProviderConfig.limiters

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    def limiters(config: ProviderConfig) -> Limiters:
        return make_limiters(config, clock=lambda: now, sleep=sleep)

    monkeypatch.setattr(ProviderConfig, "limiters", limiters)


@pytest.fixture
def fixture_project(tmp_path: Path) -> Path:
    """A config for the napoleon build of the Sphinx fixture project, in a temp folder."""
    shutil.copytree(CORE / "tests" / "fixtures" / "sphinx" / "xml-napoleon", tmp_path / "xml")
    config = tmp_path / "notinspec.yaml"
    config.write_text('project: "fixturelib"\ndocs:\n  sphinx_xml: "xml/"\n', encoding="utf-8")
    return config


@pytest.fixture
def guide_chunks(fixture_project: Path, tmp_path: Path) -> list[Chunk]:
    ingestion = ingest(load_config(fixture_project), output=tmp_path / "out")
    return [c for c in ingestion.chunks if c.source == "guide"]


@pytest.fixture(scope="session")
def urllib3_by_id(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Chunk]:
    config = load_config(CORE / "examples" / "sphinx" / "urllib3" / "notinspec.yaml")
    ingestion = ingest(config, output=tmp_path_factory.mktemp("urllib3"))
    return {c.id: c for c in ingestion.chunks}


@pytest.fixture(scope="session")
def urllib3_chunks(urllib3_by_id: dict[str, Chunk]) -> list[Chunk]:
    return [urllib3_by_id[i] for i in URLLIB3_CHUNKS]


@pytest.fixture(scope="session")
def fiit_chunks(urllib3_by_id: dict[str, Chunk]) -> list[Chunk]:
    """The chunks of the FIIT recording."""
    return [urllib3_by_id[i] for i in (*URLLIB3_CHUNKS, RETRY_CHUNK)]


# real NLI scores (notinspec.nli.TransformersNli, pinned revision) of every premise / claim pair
# the pipeline builds from the two recordings above: `guide` through `claims run --record-nli`,
# the urllib3 chunks through run_claims. Re-record after changing the extractor recordings or
# any grounding rule that changes a premise.
NLI_RECORDING = FIXTURES / "nli-claims.json"
