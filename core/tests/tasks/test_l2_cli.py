"""`python -m notinspec.tasks --level L2`: claims.json in, L2 candidates out (fakes injected)."""

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from notinspec.claims import MemoryCallLog
from notinspec.jev import LocalNliSource
from notinspec.nli import ARGMAX, NliScores
from notinspec.runner.openai_compat import FIIT
from notinspec.tasks import GenerationResult, load
from notinspec.tasks import __main__ as cli
from notinspec.tasks.l2 import ClaimPrompt, ClaimQuestion, WriterSkip
from notinspec.tasks.l2_writer import LlmClaimQuestionWriter

XML = Path(__file__).parents[1] / "fixtures" / "sphinx" / "xml-plain"


class Writer:
    name = "fake-v1"

    def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip:
        raise AssertionError("no claim should reach the writer")


class Nli:
    model_id = "stub"
    revision = "0"
    decision_rule = ARGMAX

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        raise AssertionError("no claim should reach NLI")


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_l2_writer", lambda run_id, calls: Writer())
    monkeypatch.setattr(cli, "_nli_source", lambda: LocalNliSource(Nli()))


def test_cli_l2_no_usable_claims(
    tmp_path: Path, fakes: None, capsys: pytest.CaptureFixture[str]
) -> None:
    claims = tmp_path / "claims.json"
    claims.write_text(
        json.dumps({"schema_version": 1, "versions": {}, "claims": []}), encoding="utf-8"
    )
    out = tmp_path / "tasks.json"
    code = cli.main(
        [str(XML), "--project", "fixturelib", "--docs-version", "2.0", "--level", "L2",
         "--claims", str(claims), "--out", str(out)]
    )  # fmt: skip
    assert code == 0
    assert load(out).items == ()
    assert "0 L2 items" in capsys.readouterr().out


def test_cli_has_no_provider_option(
    tmp_path: Path, fakes: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """The writer's model is only on FIIT; another provider failed every question (#101)."""
    with pytest.raises(SystemExit):
        cli.main(
            [str(XML), "--project", "fixturelib", "--docs-version", "2.0",
             "--provider", "groq", "--out", str(tmp_path / "tasks.json")]
        )  # fmt: skip
    assert "unrecognized arguments: --provider" in capsys.readouterr().err


def test_l2_writer_uses_fiit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FIIT_API_KEY", "sk-test")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    writer = cli._l2_writer("run", MemoryCallLog())
    assert isinstance(writer, LlmClaimQuestionWriter)
    assert writer.model in (FIIT.allowed_models or ())


def test_cli_l2_needs_claims(tmp_path: Path, fakes: None) -> None:
    with pytest.raises(SystemExit):
        cli.main(
            [str(XML), "--project", "fixturelib", "--docs-version", "2.0", "--level", "L2",
             "--out", str(tmp_path / "tasks.json")]
        )  # fmt: skip


def test_cli_l2_stop_saves_and_fails(
    tmp_path: Path, fakes: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Like `claims run`: what is there is saved, and the exit code says it is not complete."""
    stopped = GenerationResult((), (), "quota-exhausted")
    monkeypatch.setattr(cli, "generate_l2", lambda *args, **kwargs: stopped)
    claims = tmp_path / "claims.json"
    claims.write_text(
        json.dumps({"schema_version": 1, "versions": {}, "claims": []}), encoding="utf-8"
    )
    out = tmp_path / "tasks.json"
    code = cli.main(
        [str(XML), "--project", "fixturelib", "--docs-version", "2.0", "--level", "L0",
         "--level", "L2", "--claims", str(claims), "--out", str(out)]
    )  # fmt: skip
    assert code == 2
    assert {i.level for i in load(out).items} == {"L0"}
    err = capsys.readouterr().err
    assert "quota-exhausted" in err and f"--reuse {out}" in err


def test_cli_default_levels_unchanged(tmp_path: Path, fakes: None) -> None:
    out = tmp_path / "tasks.json"
    assert cli.main([str(XML), "--project", "fixturelib", "--docs-version", "2.0",
                     "--out", str(out)]) == 0  # fmt: skip
    assert {i.level for i in load(out).items} == {"L0", "L1"}
