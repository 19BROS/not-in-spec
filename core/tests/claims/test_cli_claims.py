"""`notinspec claims extract` with the recorded fake provider; CI never calls an LLM."""

import json
import threading
import time
from pathlib import Path

import pytest

from notinspec import cli
from notinspec.cli import main
from notinspec.runner import (
    ChatRequest,
    Completion,
    FakeProvider,
    ModelUnavailable,
    Provider,
    ProviderError,
)

GUIDE_RECORDING = Path(__file__).parent / "fixtures" / "fiit-fixturelib-guide.json"
OUTPUT = "extracted-claims.json"
QWEN = "qwen3.8-flash-next"
GEMMA = "gemma4-26b-a4b-hpc"
HAIKU = "claude-haiku-5.5-fiit"
DEFAULT = [QWEN, GEMMA]  # the extractors of the recordings; the defaults on FIIT are qwen + Haiku
RECORDED = ("--extractor", QWEN, "--extractor", GEMMA)


def _fake(_: str) -> Provider:
    return FakeProvider.load(GUIDE_RECORDING)


def _no_provider(_: str) -> Provider:
    raise ProviderError("FIIT_API_KEY is not set")


def _extract_defaults(config: Path, out: Path, *args: str) -> int:
    return main(
        ["claims", "extract", "--config", str(config), "--out", str(out), "--run-id", "t", *args]
    )


def _extract(config: Path, out: Path, *args: str) -> int:
    """With the extractors that were recorded, unless the test names its own or a provider."""
    own = "--extractor" in args or "--provider" in args
    return _extract_defaults(config, out, *args, *(() if own else RECORDED))


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def test_extract_writes_claims_and_calls(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "out"
    monkeypatch.setattr(cli, "_live_provider", _fake)
    assert _extract(fixture_project, out, "--source", "guide") == 0
    assert not (out / "claims.json").exists()  # the grounded claims come from a later step
    data = json.loads((out / OUTPUT).read_text(encoding="utf-8"))
    assert data["chunks"] == 8 and data["sources"] == ["guide"] and data["sample_chunks"] is None
    assert [e["name"] for e in data["extractors"]] == DEFAULT
    assert len(data["claims"]) == 30 and data["failures"] == []
    calls = [json.loads(line) for line in _lines(out / "llm-calls.jsonl")]
    assert len(calls) == 4  # the 8 chunks of the page in 2 requests per extractor
    # every claim points at the call that produced it
    by_call = {(c["run_id"], c["prompt_hash"]) for c in calls}
    assert all((c["run_id"], c["prompt_hash"]) in by_call for c in data["claims"])
    assert {c["model"] for c in data["claims"]} <= set(DEFAULT)
    assert f"{QWEN}: 15 claims, 8 chunks asked in 2 requests" in capsys.readouterr().out

    # a second run reuses every chunk: no provider, byte-identical output (the original call's
    # run ID stays on the claims), no new calls
    first = (out / OUTPUT).read_bytes()
    monkeypatch.setattr(cli, "_live_provider", _no_provider)
    assert _extract(fixture_project, out, "--source", "guide", "--run-id", "second") == 0
    assert (out / OUTPUT).read_bytes() == first
    assert len(_lines(out / "llm-calls.jsonl")) == 4


def test_default_extractors_follow_the_provider(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    providers: list[str] = []
    monkeypatch.setattr(cli, "_live_provider", lambda name: providers.append(name) or _fake(name))
    out = tmp_path / "fiit"
    assert _extract(fixture_project, out, "--source", "guide") == 0
    data = json.loads((out / OUTPUT).read_text(encoding="utf-8"))
    assert [e["name"] for e in data["extractors"]] == DEFAULT
    assert len(data["claims"]) == 30 and data["failures"] == []

    # the defaults on FIIT: qwen (recorded) and Haiku (no recording: it stops on its first request)
    class HaikuGone:
        def complete(self, request: ChatRequest) -> Completion:
            if request.model == HAIKU:
                raise ModelUnavailable(request.model)
            return _fake("fiit").complete(request)

    monkeypatch.setattr(cli, "_live_provider", lambda name: providers.append(name) or HaikuGone())
    assert _extract_defaults(fixture_project, tmp_path / "defaults", "--source", "guide") == 2
    printed = capsys.readouterr().out
    assert f"{QWEN}: 15 claims, 8 chunks asked in 2 requests" in printed
    assert f"{HAIKU}: 0 claims" in printed
    assert providers == ["fiit", "fiit"]

    # Groq's extractors; no recording of them, so both stop on their first request
    monkeypatch.setattr(cli, "_live_provider", lambda name: providers.append(name) or _Gone())
    capsys.readouterr()
    groq = tmp_path / "groq"
    assert _extract(fixture_project, groq, "--source", "guide", "--provider", "groq") == 2
    printed = capsys.readouterr().out
    assert "qwen/qwen3.8-27b: 0 claims, 4 chunks asked in 1 requests" in printed
    assert "openai/gpt-oss-20b: 0 claims, 4 chunks asked in 1 requests" in printed
    assert providers == ["fiit", "fiit", "groq"]


class _Gone:
    def complete(self, request: ChatRequest) -> Completion:
        raise ModelUnavailable(request.model)


def test_openrouter_has_no_default_extractors(
    fixture_project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _extract(fixture_project, tmp_path / "out", "--provider", "openrouter") == 2
    assert "name them with --extractor" in capsys.readouterr().err


def test_no_reuse_asks_again_and_replaces(
    fixture_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    monkeypatch.setattr(cli, "_live_provider", _fake)
    args = ("--source", "guide", "--extractor", QWEN)
    assert _extract(fixture_project, out, *args) == 0
    assert _extract(fixture_project, out, *args, "--no-reuse", "--run-id", "again") == 0
    assert len(_lines(out / "llm-calls.jsonl")) == 4
    assert len(_lines(out / "claims-store.jsonl")) == 16  # one answer per chunk
    # a normal run now reuses the replaced answers
    monkeypatch.setattr(cli, "_live_provider", _no_provider)
    assert _extract(fixture_project, out, *args, "--run-id", "third") == 0
    data = json.loads((out / OUTPUT).read_text(encoding="utf-8"))
    assert {c["run_id"] for c in data["claims"]} == {"again"}


def test_record_saves_a_fixture(
    fixture_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_live_provider", _fake)
    record = tmp_path / "rec.json"
    out = tmp_path / "out"
    args = ("--source", "guide", "--extractor", QWEN, "--record", str(record))
    assert _extract(fixture_project, out, *args) == 0
    assert len(json.loads(record.read_text(encoding="utf-8"))) == 2


def test_record_survives_a_failure_midway(
    fixture_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_live_provider", _fake)
    record = tmp_path / "rec.json"
    # the second extractor has no recording, so the fake provider fails on its first request
    args = ("--source", "guide", "--extractor", QWEN, "--extractor", "acme/none")
    assert _extract(fixture_project, tmp_path / "out", *args, "--record", str(record)) == 2
    assert len(json.loads(record.read_text(encoding="utf-8"))) == 2


def test_without_key_the_run_stops(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "_live_provider", _no_provider)
    out = tmp_path / "out"
    assert _extract(fixture_project, out, "--source", "guide", "--no-reuse") == 2
    assert "FIIT_API_KEY is not set" in capsys.readouterr().err
    assert not (out / OUTPUT).exists()


def test_cut_off_store_line_is_reported(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "out"
    monkeypatch.setattr(cli, "_live_provider", _counting_ok)
    args = ("--source", "guide", "--extractor", QWEN)
    assert _extract(fixture_project, out, *args) == 0
    store = out / "claims-store.jsonl"
    store.write_bytes(store.read_bytes()[:-40])  # a crash while writing the last entry
    capsys.readouterr()
    assert _extract(fixture_project, out, *args) == 0
    captured = capsys.readouterr()
    assert "removed a cut-off last line" in captured.err
    assert "1 chunks asked in 1 requests, 7 reused" in captured.out


def _counting_ok(_: str) -> Provider:
    """Answers any request with an empty claims list per section (a cut-off store test asks a
    single chunk again, which the recording does not have)."""

    class Empty:
        def complete(self, request: ChatRequest) -> Completion:
            n = request.messages[1].content.count("<section ")
            sections = [{"id": f"s{i}", "claims": []} for i in range(1, n + 1)]
            body = json.dumps({"sections": sections})
            return Completion(body, None, "stop", request.model, {"model": request.model})

    return Empty()


def test_unknown_source(
    fixture_project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _extract(fixture_project, tmp_path / "out", "--source", "nothing*") == 2
    assert "no chunk source matches nothing*" in capsys.readouterr().err


def test_extractor_flag_and_several_sources(
    fixture_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_live_provider", _fake)
    out = tmp_path / "out"
    args = ("--extractor", QWEN, "--source", "gui*", "--source", "nothing")
    assert _extract(fixture_project, out, *args) == 0
    data = json.loads((out / OUTPUT).read_text(encoding="utf-8"))
    assert [e["name"] for e in data["extractors"]] == [QWEN]
    assert data["sources"] == ["gui*", "nothing"] and data["chunks"] == 8


def test_sample_chunks(
    fixture_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sections: list[int] = []

    class Counting:
        def complete(self, request: ChatRequest) -> Completion:
            sections.append(request.messages[1].content.count("<section "))
            raise ModelUnavailable(request.model)

    monkeypatch.setattr(cli, "_live_provider", lambda _: Counting())
    out = tmp_path / "out"
    args = ("--source", "guide", "--extractor", QWEN, "--sample-chunks", "3")
    assert _extract(fixture_project, out, *args) == 2
    data = json.loads((out / OUTPUT).read_text(encoding="utf-8"))
    assert data["sample_chunks"] == 3 and data["chunks"] == 3 and sections == [3]


def test_claims_without_subcommand_prints_help() -> None:
    assert main(["claims"]) == 0


def test_a_failing_extractor_stops_the_other(
    fixture_project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    failed = threading.Event()
    calls: list[str] = []

    class GemmaBreaks:
        fake = FakeProvider.load(GUIDE_RECORDING)

        def complete(self, request: ChatRequest) -> Completion:
            calls.append(request.model)
            if request.model != QWEN:
                failed.set()
                raise RuntimeError("bug in a provider")
            failed.wait(5)  # qwen's first request is in flight when gemma fails
            time.sleep(0.2)
            return self.fake.complete(request)

    monkeypatch.setattr(cli, "_live_provider", lambda _: GemmaBreaks())
    assert _extract(fixture_project, tmp_path / "out", "--source", "guide", "--workers", "1") == 2
    assert "RuntimeError: bug in a provider" in capsys.readouterr().err
    assert sorted(calls) == [GEMMA, QWEN]  # qwen's second request not sent
