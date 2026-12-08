"""The pure parts of deploy/demo/calibration_history.py (the night calibration test)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "demo" / "calibration_history.py"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("calibration_history", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up
    spec.loader.exec_module(module)
    return module


def test_the_shipped_edits_are_22_numbered_docs_commits(script: ModuleType) -> None:
    edits = script.read_edits()
    assert len(edits) == script.DEFAULT_STEPS == 22
    assert all(e.subject.startswith("docs: ") for e in edits)
    assert len({e.marker for e in edits}) == 22
    for kind in script.PR_BRANCHES:
        assert script.read_patch(script.PRS / f"{kind}.patch").subject.startswith("docs: ")


def test_a_patch_without_a_subject_or_a_diff_is_refused(script: ModuleType, tmp_path: Path) -> None:
    bad = tmp_path / "01-x.patch"
    bad.write_text("diff --git a/x b/x\n", encoding="utf-8")
    with pytest.raises(script.Fail, match="first line"):
        script.read_patch(bad)
    bad.write_text("docs: x\n\nno diff here\n", encoding="utf-8")
    with pytest.raises(script.Fail, match="no diff"):
        script.read_patch(bad)


def test_edits_must_be_numbered_without_gaps(script: ModuleType, tmp_path: Path) -> None:
    for name in ("01-a", "03-c"):
        (tmp_path / f"{name}.patch").write_text("docs: a\n\ndiff --git a/x b/x\n", encoding="utf-8")
    with pytest.raises(script.Fail, match="expected number 02"):
        script.read_edits(tmp_path)


def test_server_run_id(script: ModuleType) -> None:
    assert script.server_run_id(48110872861, 1) == "gh-1479563978-48110872861-1"


def test_score_lines_take_the_headline_and_the_table(script: ModuleType) -> None:
    comment = "\n".join(
        [
            "Evaluation completed.",
            "",
            "**✗ Docs score 2 / 100: worse than 98 % of typical PRs · 2 of 2 models calibrated**",
            "",
            "```text",
            "model-a  z = -2.8   L3 -0.45   (A: 12 items, B: 3)  calibrated",
            "model-b  z = -1.9   L3 -0.30   (A: 12 items, B: 3)  calibrated",
            "```",
            "",
            "<!-- verdict -->",
        ]
    )
    assert script.score_lines(comment) == [
        "**✗ Docs score 2 / 100: worse than 98 % of typical PRs · 2 of 2 models calibrated**",
        "model-a  z = -2.8   L3 -0.45   (A: 12 items, B: 3)  calibrated",
        "model-b  z = -1.9   L3 -0.30   (A: 12 items, B: 3)  calibrated",
    ]
    assert script.score_lines("Evaluation completed.") == []
    assert script.score_lines(None) == []


def test_step_detail(script: ModuleType) -> None:
    run = {"steps": [{"id": "score", "status": "done", "detail": "calibration step · 2 models"}]}
    assert script.step_detail(run, "score") == "done: calibration step · 2 models"
    assert script.step_detail(run, "models") == "-"
