"""notinspec.pipeline: levels that fail or have nothing stay visible, the run goes on."""

import json
from pathlib import Path
from typing import Any

import pytest

from notinspec import cli
from notinspec.chunking import Document, chunk_document
from notinspec.inventory import Source, build_inventory
from notinspec.pipeline import (
    GenerationInput,
    Plan,
    Profile,
    execution_items,
    generation_input,
)
from notinspec.pipeline import plan_items as plan
from notinspec.results import LevelState, load
from notinspec.runner import ChatRequest, Completion
from notinspec.runner.openai_compat import parse_completion
from notinspec.tasks.models import (
    ExistsReference,
    GenerationResult,
    Subject,
    TaskText,
)
from notinspec.tasks.models import TestItem as Item

EXAMPLES = Path(__file__).parents[1] / "examples" / "sphinx"
RECORDED = Path(__file__).parent / "runner" / "fixtures" / "groq-qwen.json"


def _given() -> GenerationInput:
    chunks = chunk_document(Document("api.md", "# API\n\nNothing here."), project="sample")
    built = build_inventory(chunks)
    return generation_input(built.inventory, built.conflicts, chunks, "sample", "0" * 64)


def test_every_level_says_why_it_has_no_items() -> None:
    def broken(given: GenerationInput) -> GenerationResult:
        raise RuntimeError("reader\nexploded")

    def empty(given: GenerationInput) -> GenerationResult:
        return GenerationResult((), ())

    result = plan(
        _given(),
        Profile(levels=("L0", "L1", "L3")),
        generators={"L0": empty, "L1": broken},
    )
    states = {s.level: (s.availability, s.reason) for s in result.levels}
    assert result.items == ()
    assert states == {
        "L0": ("no-items", "No eligible tasks in this documentation"),
        "L1": ("failed", "L1 generation failed: RuntimeError: reader exploded"),
        "L2": ("skipped", "Left out by the run profile"),
        "L3": ("not-implemented", "No L3 generator yet"),
        "L4": ("out-of-scope", "L4 needs an OpenAPI mock"),
    }


def test_a_level_that_cannot_be_presented_becomes_failed() -> None:
    given = _given()
    chunk = given.chunks[0]
    reference = ExistsReference(Subject("sample.Api"), True)
    item = Item(
        "sample", chunk.id, (chunk.id,), "L0", reference.kind, reference,
        (Source("signature", section_id=chunk.section_id),),
        TaskText("Exists?", ("Is it there?", "Does it exist?")), "snapshot", "1.0",
    )  # fmt: skip
    levels = (LevelState("L0", "available"),) + tuple(
        LevelState(level, "skipped", "test") for level in ("L1", "L2", "L3", "L4")
    )

    def crash(items: Any, chunks: Any) -> Any:
        raise KeyError("chunk")

    ok, ok_levels = execution_items(Plan((item,), levels), given.chunks)
    assert [i.info.id for i in ok] == [item.id] and ok_levels == levels
    failed, failed_levels = execution_items(
        Plan((item,), levels), given.chunks, presenters={"L0": crash}
    )
    assert failed == ()
    assert failed_levels[0] == LevelState("L0", "failed", "L0 evaluation failed: KeyError: 'chunk'")


def test_profile_rejects_nonsense() -> None:
    with pytest.raises(ValueError):
        Profile(per_level=0)
    with pytest.raises(ValueError):
        Profile(levels=())


class _Recorded:
    """The recorded Groq envelope with a fixed answer: replays real response parsing, no LLM."""

    def __init__(self) -> None:
        self.body = json.loads(RECORDED.read_text(encoding="utf-8"))[0]["response"]
        self.calls = 0

    def complete(self, request: ChatRequest) -> Completion:
        self.calls += 1
        choice = dict(self.body["choices"][0])
        choice["message"] = {"role": "assistant", "content": "Yes"}
        return parse_completion(
            self.body | {"model": request.model, "choices": [choice]}, request.model
        )


@pytest.mark.parametrize("library", ["urllib3", "hydra-zen"])
def test_run_command_end_to_end(
    library: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _Recorded()
    monkeypatch.setattr(cli, "_live_provider", lambda name: provider)
    config = str(EXAMPLES / library / "notinspec.yaml")
    code = cli.main(
        ["run", "--config", config, "--out", str(tmp_path), "--per-level", "1",
         "--mode", "none"]
    )  # fmt: skip
    assert code == 0
    results = load(tmp_path)
    states = {s.level: s.availability for s in results.levels}
    assert states == {
        "L0": "available",
        "L1": "available",
        "L2": "not-implemented",
        "L3": "not-implemented",
        "L4": "out-of-scope",
    }
    assert {i.level for i in results.items} == {"L0", "L1"}
    assert len(results.results) == provider.calls == 2
    assert all(r.status == "evaluated" for r in results.results)
    assert results.modes == ("none",)
    # every raw response is logged (append-only)
    assert len((tmp_path / "calls.jsonl").read_text("utf-8").splitlines()) == 2


def test_run_records_then_replays_both_context_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    provider = _Recorded()
    monkeypatch.setattr(cli, "_live_provider", lambda name: provider)
    config = str(EXAMPLES / "urllib3" / "notinspec.yaml")
    recording = str(tmp_path / "replay.json")
    original, replay = tmp_path / "original", tmp_path / "replayed"
    args = ["run", "--config", config, "--level", "L0", "--level", "L1", "--per-level", "1"]
    assert cli.main([*args, "--out", str(original), "--record", recording]) == 0
    assert provider.calls == 4

    def unexpected_provider(name):
        pytest.fail(f"replay requested the live provider {name}")

    monkeypatch.setattr(cli, "_live_provider", unexpected_provider)
    assert cli.main([*args, "--out", str(replay), "--replay", recording]) == 0
    assert load(original).results == load(replay).results
    durations = json.loads((replay / "timings.json").read_bytes())["seconds"]
    assert set(durations) == {
        "ingestion",
        "generation",
        "presentation",
        "model_requests",
        "evaluation",
        "total",
    }
    assert all(0 <= seconds <= durations["total"] for seconds in durations.values())
    diagnoses = json.loads((replay / "diagnoses.json").read_bytes())["diagnoses"]
    assert diagnoses == json.loads((original / "diagnoses.json").read_bytes())["diagnoses"]
    assert provider.calls == 4


def test_run_asks_l0_and_l1_with_retrieved_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    provider = _Recorded()
    monkeypatch.setattr(cli, "_live_provider", lambda name: provider)
    config = str(EXAMPLES / "urllib3" / "notinspec.yaml")
    assert (
        cli.main(
            [
                "run",
                "--config",
                config,
                "--out",
                str(tmp_path),
                "--per-level",
                "1",
                "--level",
                "L0",
                "--level",
                "L1",
                "--mode",
                "retrieved",
            ]
        )
        == 0
    )
    results = load(tmp_path)
    assert {(row.level, row.mode, row.status) for row in results.results} == {
        ("L0", "retrieved", "evaluated"),
        ("L1", "retrieved", "evaluated"),
    }
    attempts = [
        json.loads(line) for line in (tmp_path / "calls.jsonl").read_text("utf-8").splitlines()
    ]
    assert all(
        "Reference documentation:" in entry["request"]["messages"][1]["content"]
        for entry in attempts
    )


def test_run_uses_project_models_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from dataclasses import replace

    provider = _Recorded()
    loader = cli.load_config
    monkeypatch.setattr(cli, "_live_provider", lambda name: provider)
    monkeypatch.setattr(
        cli, "load_config", lambda path: replace(loader(path), pr_models=("test/backup",))
    )
    config = str(EXAMPLES / "urllib3" / "notinspec.yaml")
    args = [
        "run",
        "--config",
        config,
        "--mode",
        "none",
        "--level",
        "L0",
        "--per-level",
        "1",
        "--out",
        str(tmp_path),
    ]
    assert cli.main(args) == 0
    assert [row.model for row in load(tmp_path).models] == ["test/backup"]
    assert cli.main([*args, "--model", "test/override"]) == 0
    assert [row.model for row in load(tmp_path).models] == ["test/override"]
