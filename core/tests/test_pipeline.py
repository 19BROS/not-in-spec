"""notinspec.pipeline: levels that fail or have nothing stay visible, the run goes on."""

import json
from pathlib import Path
from typing import Any

import pytest

from notinspec import cli
from notinspec.chunking import Document, chunk_blocks, chunk_document
from notinspec.inventory import Source, build_inventory
from notinspec.pipeline import (
    GenerationInput,
    Plan,
    Profile,
    capped,
    execution_items,
    generation_input,
)
from notinspec.pipeline import plan_items as plan
from notinspec.results import LevelState, load
from notinspec.runner import ChatRequest, Completion
from notinspec.runner.openai_compat import parse_completion
from notinspec.sphinx import read_sphinx_xml
from notinspec.tasks.models import (
    ExistsReference,
    GenerationResult,
    Subject,
    TaskText,
)
from notinspec.tasks.models import TestItem as Item

EXAMPLES = Path(__file__).parents[1] / "examples" / "sphinx"
RECORDED = Path(__file__).parent / "runner" / "fixtures" / "groq-qwen.json"
FIXTURE = Path(__file__).parent / "fixtures" / "sphinx" / "xml-plain"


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
        "L3": "available",
        "L4": "out-of-scope",
    }
    assert {i.level for i in results.items} == {"L0", "L1", "L3"}
    assert len(results.results) == provider.calls == 3
    assert all(r.status == "evaluated" for r in results.results)
    assert results.modes == ("none",)
    # every raw response is logged (append-only)
    assert len((tmp_path / "calls.jsonl").read_text("utf-8").splitlines()) == 3


def test_run_classifies_truncated_l3_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    class Truncated(_Recorded):
        def complete(self, request: ChatRequest) -> Completion:
            answer = super().complete(request)
            assert request.messages[-1].content.endswith("Reply with Python code.")
            return Completion("import urllib3", None, "length", answer.model, answer.raw)

    provider = Truncated()
    monkeypatch.setattr(cli, "_live_provider", lambda name: provider)
    config = str(EXAMPLES / "urllib3" / "notinspec.yaml")
    assert (
        cli.main(
            ["run", "--config", config, "--out", str(tmp_path), "--level", "L3", "--per-level", "1"]
        )
        == 0
    )
    results = load(tmp_path)
    assert {row.mode for row in results.results} == {"none", "gold"}
    assert all(
        row.category == "invalid-format" and row.detail["finish_reason"] == "length"
        for row in results.results
    )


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


def _sphinx_given(xml: Path, project: str) -> GenerationInput:
    sphinx = read_sphinx_xml(xml)
    chunks = [c for d in sphinx.documents for c in chunk_blocks(d, project=project)]
    built = build_inventory(chunks)
    return generation_input(built.inventory, built.conflicts, chunks, project, "0" * 64)


def test_generation_input_carries_the_examples_and_their_call_records() -> None:
    given = _sphinx_given(FIXTURE, "fixturelib")
    rows = [
        (
            example.lang,
            example.code.splitlines()[0],
            [
                (
                    c.symbol,
                    c.resolved_by,
                    {a.parameter: [v.literal for v in a.values] for a in c.args},
                )
                for c in records.calls
            ],
            [u.reason for u in records.unresolved],
        )
        for example, records in given.examples
    ]
    assert rows == [
        ("pycon", ">>> receive(4)", [("fixturelib.receive", "name", {"size": [4]})], []),
        ("python", "conn.close()", [], ["unknown-type"]),
        (
            "python",
            'conn = connect("example.com", timeout=2.5)',
            [("fixturelib.connect", "name", {"host": ["example.com"], "timeout": [2.5]})],
            [],
        ),
        ("default", "    def close(self) -> None:", [], []),
        (
            "python",
            'connect("example.com")',
            [("fixturelib.connect", "name", {"host": ["example.com"]})],
            [],
        ),
    ]  # fmt: skip
    assert all(records.example_id == example.id for example, records in given.examples)
    assert given.examples == _sphinx_given(FIXTURE, "fixturelib").examples


@pytest.mark.parametrize(
    ("library", "calls", "symbols"),
    # urllib3: 6 `ProxyManager(…).request` calls are the inherited `PoolManager.request` (#88)
    [("urllib3", 122, 21), ("trio", 224, 58), ("hydra-zen", 379, 22)],
)
def test_generation_input_has_call_records_of_the_example_libraries(
    library: str, calls: int, symbols: int
) -> None:
    """What L3 builds on; symbols only examples call stay out of the inventory."""
    given = _sphinx_given(EXAMPLES / library / "xml", library)
    records = [call for _, r in given.examples for call in r.calls]
    assert (len(records), len({call.symbol for call in records})) == (calls, symbols)
    assert {call.symbol for call in records} <= {s.path for s in given.inventory.symbols}


def _exists(given: GenerationInput, name: str, exists: bool) -> Item:
    chunk = given.chunks[0]
    reference = ExistsReference(Subject(f"sample.{name}"), exists)
    return Item(
        "sample", chunk.id, (chunk.id,), "L0", reference.kind, reference,
        (Source("signature", section_id=chunk.section_id),),
        TaskText("Exists?", ("Is it there?", "Does it exist?")), "snapshot", "1.0",
    )  # fmt: skip


def test_the_cap_takes_yes_and_no_in_turn_and_keeps_the_generators_order() -> None:
    given = _given()
    items = [_exists(given, f"N{i}", False) for i in range(7)] + [
        _exists(given, f"Y{i}", True) for i in range(3)
    ]
    four = capped(items, 4)
    assert [i.reference.subject.symbol for i in four] == [  # type: ignore[union-attr]
        "sample.N0", "sample.N1", "sample.Y0", "sample.Y1",
    ]  # fmt: skip
    assert capped(items, None) == capped(items, 10) == tuple(items)
    assert capped(items, 8) == capped(list(items), 8)


@pytest.mark.parametrize("library", ["urllib3", "trio", "hydra-zen"])
def test_a_capped_level_keeps_yes_and_no_balanced(library: str) -> None:
    given = _sphinx_given(EXAMPLES / library / "xml", library)
    items = plan(given, Profile(levels=("L0", "L1"), per_level=10)).items
    answers = [i.reference.exists for i in items if isinstance(i.reference, ExistsReference)]
    assert answers and abs(answers.count(True) - answers.count(False)) <= 1
    kinds = {i.question_kind for i in items if i.level == "L1"}
    assert len(kinds) >= 2, kinds
    assert items == plan(given, Profile(levels=("L0", "L1"), per_level=10)).items


def test_models_under_test_on_the_fiit_proxy_think_as_measured() -> None:
    """SPEC §8, 2026-12-08: qwen and DeepSeek with thinking off, Luna reasons within its cap."""
    from notinspec.pipeline import model_under_test
    from notinspec.runner.openai_compat import FIIT, FIIT_MODELS_UNDER_TEST

    params = {m: model_under_test(m, "fiit").params for m in FIIT_MODELS_UNDER_TEST}
    assert params == {
        "qwen3.8-flash-next": {"max_tokens": 512, "temperature": 0.0, "thinking": False},
        "gpt-6-luna-fiit": {"max_tokens": 2048, "temperature": 0.0},
        "deepseek-v4.1-flash-openrouter": {
            "max_tokens": 512,
            "temperature": 0.0,
            "reasoning_enabled": False,
        },
    }
    assert FIIT.allowed_models is not None
    assert set(FIIT_MODELS_UNDER_TEST) <= FIIT.allowed_models
    # every setting is a ChatRequest field, so the executor can send it
    for model, sent in params.items():
        ChatRequest(model, (), **sent)
