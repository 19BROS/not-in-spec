import json
from dataclasses import replace
from pathlib import Path

import pytest

from notinspec.chunking import Document, chunk_document
from notinspec.inventory import Inventory, Source, Symbol
from notinspec.pipeline import DEMO, generation_input
from notinspec.tasks import survey

FIXTURE = Path(__file__).parents[1] / "fixtures" / "sphinx" / "xml-plain"


def test_real_sphinx_fixture_uses_demo_limit_and_serializable_sample(monkeypatch):
    monkeypatch.setattr(survey, "DEMO", replace(DEMO, per_level=2))
    report = survey.survey_xml("fixturelib", FIXTURE)
    assert report["ok"]
    assert report["per_level_limit"] == 2
    assert all(row["sampled"] == 2 for row in report["levels"])
    assert all(row["generated"] > 2 for row in report["levels"])
    assert len(report["sample"]["items"]) == 4
    assert all(report["checks"].values())
    assert report["symbols"] > 0 and report["signatures"] > 0
    assert report["snapshot_hash"] and report["reader_version"]


def given(symbols=False):
    chunks = chunk_document(Document("guide.md", "# Guide\nOnly prose."), project="prose")
    inventory = Inventory(
        (Symbol("prose.thing", "attribute", (Source("signature", chunks[0].section_id),)),)
        if symbols
        else ()
    )
    return generation_input(inventory, (), chunks, "prose", "snapshot")


@pytest.mark.parametrize("symbols", [False, True])
def test_no_signatures_is_not_a_crash(symbols):
    report = survey.survey_input(given(symbols))
    assert report["ok"]
    l1 = next(r for r in report["levels"] if r["level"] == "L1")
    assert l1["availability"] == "no-items"
    assert l1["reason"] and l1["sampled"] == 0
    if not symbols:
        assert all(r["availability"] == "no-items" and r["reason"] for r in report["levels"])


def test_generator_exception_is_failure_not_successful_empty_result(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("deliberate failure")

    monkeypatch.setattr(survey, "generate_l0", broken)
    report = survey.survey_input(given())
    assert not report["ok"]
    assert report["levels"][0]["availability"] == "failed"
    assert "deliberate failure" in report["levels"][0]["reason"]
    assert report["levels"][1]["availability"] == "no-items"


def test_cli_continues_after_bad_input_and_returns_nonzero(tmp_path):
    output = tmp_path / "report.json"
    assert (
        survey.main(
            [
                "--case",
                f"missing={tmp_path / 'missing'}",
                "--case",
                f"fixturelib={FIXTURE}",
                "--out",
                str(output),
            ]
        )
        == 1
    )
    reports = json.loads(output.read_text())["projects"]
    assert not reports[0]["ok"] and reports[0]["error"]
    assert reports[1]["ok"]
    previous = output.read_bytes()
    with pytest.raises(SystemExit):
        survey.main(["--case", f"fixturelib={FIXTURE}", "--out", str(output)])
    assert output.read_bytes() == previous


@pytest.mark.parametrize("cases", [["bad"], ["=folder"], ["name="], ["same=a", "same=b"]])
def test_cli_rejects_bad_cases(tmp_path, cases):
    args = [argument for case in cases for argument in ("--case", case)]
    with pytest.raises(SystemExit):
        survey.main([*args, "--out", str(tmp_path / "report.json")])


def test_repeat_generation_detects_unstable_wording(monkeypatch):
    original = survey.generate_l1
    calls = 0

    def unstable(*args, **kwargs):
        nonlocal calls
        calls += 1
        result = original(*args, **kwargs)
        items = tuple(
            replace(i, wording=replace(i.wording, text=f"{i.wording.text} ({calls})"))
            for i in result.items
        )
        return replace(result, items=items)

    monkeypatch.setattr(survey, "generate_l1", unstable)
    result = survey.survey_xml("fixturelib", FIXTURE)
    assert not result["ok"]
    assert not result["checks"]["deterministic"]
