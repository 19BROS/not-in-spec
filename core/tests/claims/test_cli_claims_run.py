"""`notinspec claims run` end to end: recorded FIIT answers and recorded NLI scores (SPEC §13)."""

import json
import re
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import NoReturn

import httpx2
import pytest

from notinspec import cli
from notinspec.chunking import Chunk
from notinspec.claims import (
    GEMMA_EXTRACTOR,
    QWEN_EXTRACTOR,
    ExtractorSpec,
    MemoryCallLog,
    extract_claims,
    ground_claims,
    pipeline,
    run_claims,
)
from notinspec.config import load_config
from notinspec.ingestion import Ingestion, ingest
from notinspec.jev import JevClient, JevNliSource, LocalNliSource, NliSource
from notinspec.nli import (
    MODEL_ID,
    REVISION,
    NliModel,
    NliScores,
    NliUnavailable,
    RecordedNli,
    SectionNli,
)
from notinspec.runner import (
    ChatRequest,
    Completion,
    FakeProvider,
    ModelClient,
    Provider,
    ProviderError,
)

CORE = Path(__file__).parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
GUIDE_RECORDING = FIXTURES / "fiit-fixturelib-guide.json"
RECORDED = (QWEN_EXTRACTOR, GEMMA_EXTRACTOR)  # the recordings' extractors (runs 009-011)
QWEN, GEMMA = (s.name for s in RECORDED)
URLLIB3_RECORDING = FIXTURES / "fiit-urllib3-demo.json"
NLI_RECORDING = FIXTURES / "nli-claims.json"  # see conftest.py
URLLIB3_CHUNKS = ("567cff0c95e2e342", "0f1fe6bd0dcdec3d", "00fb7285ec99b133", "dab80b5788c33002")


def _fake(_: str) -> Provider:
    return FakeProvider.load(GUIDE_RECORDING)


def _no_provider(_: str) -> Provider:
    raise ProviderError("FIIT_API_KEY is not set")


def _recorded() -> NliSource:
    return LocalNliSource(RecordedNli.load(NLI_RECORDING))


def _run(config: Path, out: Path, *args: str) -> int:
    # the extractors of the recordings, unless the test names its own (gemma is no longer a default)
    own = "--extractor" in args
    extractors = () if own else ("--extractor", QWEN, "--extractor", GEMMA)
    return cli.main(
        [
            "claims",
            "run",
            "--config",
            str(config),
            "--out",
            str(out),
            "--run-id",
            "t",
            *args,
            *extractors,
        ]
    )


def test_run_writes_grounded_claims_and_a_report(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "out"
    monkeypatch.setattr(cli, "_live_provider", _fake)
    monkeypatch.setattr(cli, "_nli_source", _recorded)
    assert _run(fixture_project, out, "--source", "guide") == 0
    data = json.loads((out / "claims.json").read_text(encoding="utf-8"))
    assert data["chunks"] == 8 and data["sources"] == ["guide"]
    assert data["prompt_version"] == 2
    assert data["versions"]["nli_model"] == MODEL_ID
    assert data["versions"]["nli_revision"] == REVISION
    assert data["versions"]["decision_rule"] == "argmax"
    assert [e["thinking"] for e in data["extractors"]] == [False, False]
    assert data["counts"] == {
        QWEN: {
            "kept": 12, "citation_not_found": 0, "not_checkable": 2, "nli_neutral": 1,
            "nli_contradiction": 0, "id_missing": 0,
        },
        GEMMA: {
            "kept": 12, "citation_not_found": 0, "not_checkable": 3, "nli_neutral": 0,
            "nli_contradiction": 0, "id_missing": 0,
        },
    }  # fmt: skip
    claims = data["claims"]
    assert len(claims) == 30
    kept = [c for c in claims if c["status"] == "kept"]
    assert all(c["premise"] and c["nli"]["entailment"] > 0.5 for c in kept)
    unchecked = [c for c in claims if c["status"] == "not_checkable"]
    assert all(c["premise"] is None and c["nli"] is None for c in unchecked)
    # every grounded claim still points at the call that produced it
    calls = [json.loads(line) for line in (out / "llm-calls.jsonl").read_text("utf-8").splitlines()]
    assert {(c["run_id"], c["prompt_hash"]) for c in calls} >= {
        (c["claim"]["run_id"], c["claim"]["prompt_hash"]) for c in claims
    }
    printed = capsys.readouterr().out
    assert f"{GEMMA}: 12 kept, 0 citation_not_found, 3 not_checkable" in printed

    page = (out / "claims.html").read_text(encoding="utf-8")
    assert "<script" not in page and "fixturelib: claims" in page
    assert page.count("<td class=kept>kept") == 24

    # a second run reuses every answer and gives the same bytes
    first = (out / "claims.json").read_bytes()
    monkeypatch.setattr(cli, "_live_provider", _no_provider)
    assert _run(fixture_project, out, "--source", "guide", "--run-id", "second") == 0
    assert (out / "claims.json").read_bytes() == first


def test_missing_nli_stops_before_any_llm_call(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unavailable() -> NliSource:
        raise NliUnavailable("NLI needs the optional dependencies: notinspec[nli]")

    asked: list[str] = []
    monkeypatch.setattr(cli, "_live_provider", lambda name: asked.append(name) or _fake(name))
    monkeypatch.setattr(cli, "_nli_source", unavailable)
    assert _run(fixture_project, tmp_path / "out", "--source", "guide") == 2
    assert "notinspec[nli]" in capsys.readouterr().err
    assert asked == [] and not (tmp_path / "out" / "claims.json").exists()


def test_jev_is_the_default_nli_and_needs_the_key(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("NLI_PROVIDER", raising=False)
    monkeypatch.delenv("FIIT_API_KEY", raising=False)
    asked: list[str] = []
    monkeypatch.setattr(cli, "_live_provider", lambda name: asked.append(name) or _fake(name))
    assert _run(fixture_project, tmp_path / "out", "--source", "guide") == 2
    assert "jev needs FIIT_API_KEY" in capsys.readouterr().err
    assert asked == []


def test_run_on_jev_logs_its_decisions_with_the_run(
    fixture_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wiring, not accuracy: a stand-in for jev says `stated` 0.9 to every claim."""
    states: list[dict[str, str]] = []

    def jev(request: httpx2.Request) -> httpx2.Response:
        sent = json.loads(request.content)
        states.append(sent["state"])
        body = {"model": "typesafe/jev-1.14-20261014", "answers": {"stated": {"noul": 0.9}}}
        return httpx2.Response(200, json=body, headers={"x-litellm-response-cost": "0.00002"})

    client = JevClient("k", transport=httpx2.MockTransport(jev), sleep=lambda _: None)
    monkeypatch.setattr(cli, "_live_provider", _fake)
    monkeypatch.setattr(cli, "_nli_source", lambda: JevNliSource(client))
    out = tmp_path / "out"
    assert _run(fixture_project, out, "--source", "guide", "--extractor", QWEN) == 0
    data = json.loads((out / "claims.json").read_text(encoding="utf-8"))
    assert data["versions"]["nli_model"] == "jev-openrouter/stated-v1"
    assert data["versions"]["nli_revision"] == "typesafe/jev-1.14-20261014"
    assert data["versions"]["decision_rule"] == "stated>=0.7"
    scored = [c for c in data["claims"] if c["nli"]]
    assert scored and {c["nli"]["answered_model"] for c in scored} == {"typesafe/jev-1.14-20261014"}
    assert {c["nli"]["entailment"] for c in scored} == {0.9}
    assert {c["status"] for c in scored} <= {"kept", "id_missing"}
    # the section and the excerpt apart; the premise text joins them with ": "
    by_premise = {c["premise"]: c for c in scored}
    for state in states:
        assert state["project"] == "fixturelib" and state["docs_section"].startswith("fixturelib")
        assert f"{state['docs_section']}: {state['docs_excerpt']}" in by_premise
    calls = [json.loads(line) for line in (out / "llm-calls.jsonl").read_text("utf-8").splitlines()]
    decisions = [c for c in calls if c["role"] == "decision"]
    assert len(decisions) == len(states) == _nli_entries(fixture_project, tmp_path)
    assert {(c["run_id"], c["model"], c["extractor"], c["cost_usd"]) for c in decisions} == {
        ("t", "jev-openrouter", "stated", 0.00002)
    }


def test_record_nli_is_for_the_local_model(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = JevClient("k", transport=httpx2.MockTransport(print), sleep=lambda _: None)
    monkeypatch.setattr(cli, "_live_provider", _fake)
    monkeypatch.setattr(cli, "_nli_source", lambda: JevNliSource(client))
    args = ("--source", "guide", "--record-nli", str(tmp_path / "nli.json"))
    assert _run(fixture_project, tmp_path / "out", *args) == 2
    assert "--record-nli records the local model" in capsys.readouterr().err


def _nli_entries(fixture_project: Path, tmp_path: Path) -> int:
    """Premise / claim pairs NLI scores for qwen's guide claims."""
    ingestion = ingest(load_config(fixture_project), output=tmp_path / "count")
    guide = [c for c in ingestion.chunks if c.source == "guide"]
    result = extract_claims(
        guide, QWEN_EXTRACTOR, ModelClient(FakeProvider.load(GUIDE_RECORDING)), "r",
        MemoryCallLog(),
    )  # fmt: skip
    counting = _Counting(RecordedNli.load(NLI_RECORDING))
    ground_claims([result], ingestion.chunks, ingestion.inventory, counting, project="fixturelib")
    return len(set(counting.pairs))


def test_record_nli_saves_the_scores(
    fixture_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_live_provider", _fake)
    monkeypatch.setattr(cli, "_nli_source", _recorded)
    record = tmp_path / "nli.json"
    args = ("--source", "guide", "--extractor", QWEN, "--record-nli", str(record))
    assert _run(fixture_project, tmp_path / "out", *args) == 0
    entries = json.loads(record.read_text(encoding="utf-8"))
    assert len(entries) == _nli_entries(fixture_project, tmp_path) > 0
    assert {e["revision"] for e in entries} == {REVISION}


def test_record_nli_keeps_the_scores_when_a_later_step_fails(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*_: object) -> NoReturn:
        raise RuntimeError("after NLI")

    expected = _nli_entries(fixture_project, tmp_path)
    monkeypatch.setattr(cli, "_live_provider", _fake)
    monkeypatch.setattr(cli, "_nli_source", _recorded)
    monkeypatch.setattr(pipeline, "_decide", broken)
    record = tmp_path / "nli.json"
    args = ("--source", "guide", "--extractor", QWEN, "--record-nli", str(record))
    assert _run(fixture_project, tmp_path / "out", *args) == 2
    assert "after NLI" in capsys.readouterr().err
    assert len(json.loads(record.read_text(encoding="utf-8"))) == expected


@pytest.fixture(scope="module")
def urllib3(tmp_path_factory: pytest.TempPathFactory) -> Ingestion:
    config = load_config(CORE / "examples" / "sphinx" / "urllib3" / "notinspec.yaml")
    return ingest(config, output=tmp_path_factory.mktemp("urllib3"))


def _urllib3_run(ingestion: Ingestion, nli: NliModel, **kw: object) -> pipeline.ClaimsRun:
    by_id: dict[str, Chunk] = {c.id: c for c in ingestion.chunks}
    return run_claims(
        [by_id[i] for i in URLLIB3_CHUNKS],
        RECORDED,
        ModelClient(FakeProvider.load(URLLIB3_RECORDING), max_attempts=1),
        nli,
        "r",
        MemoryCallLog(),
        sections=ingestion.chunks,
        inventory=ingestion.inventory,
        project=ingestion.project,
        **kw,  # type: ignore[arg-type]
    )


def test_run_claims_on_urllib3_demo_chunks(
    urllib3: Ingestion, golden: Callable[[str, object], None]
) -> None:
    """Docstrings and a guide section of urllib3: real answers, real NLI scores (replayed)."""
    result = _urllib3_run(urllib3, RecordedNli.load(NLI_RECORDING))
    statuses = [c.status for c in result.claims]
    assert len(statuses) == 168
    assert statuses.count("kept") == 147 and statuses.count("not_checkable") == 18
    golden("urllib3-demo-grounded", result.claims)


class _Counting:
    """NLI that records the pairs it scores and from which thread."""

    def __init__(self, inner: NliModel) -> None:
        self.model_id, self.revision = inner.model_id, inner.revision
        self.decision_rule = inner.decision_rule
        self.inner = inner
        self.pairs: list[tuple[str, str]] = []
        self.threads: set[str] = set()

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        self.pairs.extend(pairs)
        self.threads.add(threading.current_thread().name)
        return self.inner.score(pairs)


class _Sections(_Counting):
    """A `SectionNli` on recorded scores: the section and the excerpt must join to the premise
    text, and `score` must never be called."""

    def __init__(self, inner: NliModel) -> None:
        super().__init__(inner)
        self.items: list[tuple[str, str, str]] = []

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        raise AssertionError("a SectionNli gets the section and the excerpt apart")

    def score_sections(self, items: Sequence[tuple[str, str, str]]) -> list[NliScores]:
        self.items.extend(items)
        return self.inner.score([(f"{s}: {e}", c) for s, e, c in items])


def test_a_section_nli_gets_the_section_and_the_excerpt_apart(urllib3: Ingestion) -> None:
    """Grounding asks jev's `stated` about the section and the excerpt as two fields; with the
    same scores, the decisions are the same as from the premise text."""
    nli = _Sections(RecordedNli.load(NLI_RECORDING))
    assert isinstance(nli, SectionNli)
    sections = _urllib3_run(urllib3, nli)
    assert sections.claims == _urllib3_run(urllib3, RecordedNli.load(NLI_RECORDING)).claims
    assert len(nli.items) == len(set(nli.items)) > 0
    with_parameter = [s for s, _, _ in nli.items if s.endswith(" > total")]
    assert with_parameter  # a parameter entry's name is part of the section (`Retry > total`)


def test_grounding_while_extracting_gives_the_same_result(urllib3: Ingestion) -> None:
    nli = _Counting(RecordedNli.load(NLI_RECORDING))
    streamed = _urllib3_run(urllib3, nli, workers=2)
    assert nli.threads == {threading.main_thread().name}  # NLI never runs in a worker thread
    assert len(nli.pairs) == len(set(nli.pairs))  # every pair scored once
    by_id = {c.id: c for c in urllib3.chunks}
    chunks = [by_id[i] for i in URLLIB3_CHUNKS]
    fake = FakeProvider.load(URLLIB3_RECORDING)
    results = [extract_claims(chunks, s, ModelClient(fake), "r", MemoryCallLog()) for s in RECORDED]
    after = ground_claims(
        results, urllib3.chunks, urllib3.inventory, RecordedNli.load(NLI_RECORDING),
        project=urllib3.project,
    )  # fmt: skip
    assert streamed.claims == after
    assert tuple(r.claims for r in streamed.results) == tuple(r.claims for r in results)


def test_a_failing_extractor_stops_the_run_and_the_other_extractor(urllib3: Ingestion) -> None:
    class Broken:
        def __init__(self) -> None:
            self.fake = FakeProvider.load(URLLIB3_RECORDING)

        def complete(self, request: ChatRequest) -> Completion:
            if request.model == GEMMA:
                raise RuntimeError("bug in a provider")
            return self.fake.complete(request)

    by_id = {c.id: c for c in urllib3.chunks}
    with pytest.raises(RuntimeError, match="bug in a provider"):
        run_claims(
            [by_id[i] for i in URLLIB3_CHUNKS], RECORDED,
            ModelClient(Broken(), max_attempts=1), RecordedNli.load(NLI_RECORDING), "r",
            MemoryCallLog(), sections=urllib3.chunks, inventory=urllib3.inventory,
            project=urllib3.project,
        )  # fmt: skip


class _Gated:
    """One claim per section. Each model's first request answers at once; later ones wait for
    `gate`, so the test decides when they come back."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.calls: Counter[str] = Counter()
        self._lock = threading.Lock()

    def complete(self, request: ChatRequest) -> Completion:
        with self._lock:
            self.calls[request.model] += 1
            first = self.calls[request.model] == 1
        if not first:
            self.gate.wait(5)
        ids = re.findall(r'<section id="(s\d+)"', request.messages[1].content)
        claim = {"claim": "It works.", "citation": "works", "type": "fact"}
        content = json.dumps({"sections": [{"id": s, "claims": [claim]} for s in ids]})
        return Completion(content, None, "stop", request.model, {"model": request.model})


def test_an_error_while_grounding_stops_the_extractors(
    fixture_project: Path, tmp_path: Path
) -> None:
    ingestion = ingest(load_config(fixture_project), output=tmp_path / "out")
    guide = [c for c in ingestion.chunks if c.source == "guide"]
    chunks = [replace(c, source=f"page{i}") for i, c in enumerate(guide)]  # a request each
    specs = (ExtractorSpec("a", "acme/a"), ExtractorSpec("b", "acme/b"))
    provider = _Gated()
    with pytest.raises(ValueError, match="not in `sections`"):  # grounding fails on claim 1
        run_claims(
            chunks, specs, ModelClient(provider, max_attempts=1), RecordedNli({}), "r",
            MemoryCallLog(), sections=(), inventory=ingestion.inventory,
            project=ingestion.project,
        )  # fmt: skip
    provider.gate.set()  # the requests in flight come back...
    for thread in threading.enumerate():
        if thread.name.startswith("claims-"):
            thread.join(5)
    # ...and nothing more is sent: at most the first request and one in flight, not 8
    assert all(n <= 2 for n in provider.calls.values()), provider.calls
