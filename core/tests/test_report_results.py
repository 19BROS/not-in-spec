"""The PR comment block and the HTML report of an evaluated run (SCRUM-42)."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from notinspec import results, scoring_groups
from notinspec.cost import EMPTY, RoleCost, RunCost
from notinspec.report import (
    VERDICT_SLOT,
    render_results_comment,
    render_results_report,
    render_score_comment,
    score_texts,
    worst_sections,
)

SAMPLE = Path(__file__).parents[2] / "web" / "src" / "fixtures" / "run-results.sample.json"
WEB = "https://notinspec.example/#/runs/r1"


def sample() -> results.RunResults:
    return results.loads(SAMPLE.read_bytes())


def test_worst_sections_rank_within_a_level_highest_level_first() -> None:
    rows = worst_sections(sample(), 20)
    levels = [s.level for s, _ in rows]
    assert levels == sorted(levels, reverse=True)
    assert all(n > 0 for _, n in rows)
    # every failed answer of the sample is from qwen; its L3 sections come first
    assert [(s.breadcrumb.split(" > ")[-1], s.level, s.mode) for s, _ in rows[:2]] == [
        ("Making Requests", "L3", "none"),
        ("Retrying Requests", "L3", "none"),
    ]
    assert len(worst_sections(sample(), 2)) == 2


def test_comment_has_levels_per_model_and_mode_sections_links_and_the_verdict_slot() -> None:
    comment = render_results_comment(sample(), WEB)
    assert comment.startswith("Evaluation completed.")
    assert VERDICT_SLOT in comment  # role 7 puts the regression verdict here
    assert "| Level | `openai/gpt-oss-20b` no context | `qwen/qwen3.8-27b` no context |" in comment
    assert "| L1 | – | 1/3 (33 %) | 2/3 (67 %) |" in comment
    assert "L2 (" in comment and "L4 (" in comment  # unavailable levels say why
    assert "`openai/gpt-oss-20b` stopped" in comment
    assert (
        f"]({WEB}/results?section=700a3c199769b228&model=qwen%2Fqwen3.8-27b&mode=none)" in comment
    )
    assert "https://notinspec.example/api/runs/r1/report.html" in comment
    assert "average" not in comment.replace("never averaged", "")


def test_comment_counts_only_findings_that_need_no_review() -> None:
    findings = [
        {"check": "K2", "confidence": "medium"},
        {"check": "K2", "confidence": "high"},
        {"check": "K5a", "confidence": "low"},
    ]
    comment = render_results_comment(sample(), WEB, findings)
    assert "**Findings in the docs:** 2 K2." in comment
    assert "Findings" not in render_results_comment(sample(), WEB, findings[2:])


def test_comment_cells_escape_markdown_and_html() -> None:
    run = sample()
    model = replace(run.models[1], model="a|<b>")
    renamed = [
        replace(r, model="a|<b>") if r.model == run.models[1].model else r for r in run.results
    ]
    run = replace(run, models=(run.models[0], model), results=tuple(renamed))
    comment = render_results_comment(results.loads(results.dumps(run)), WEB)
    assert r"`a\|&lt;b&gt;`" in comment and "<b>" not in comment


def test_report_shows_results_failed_answers_and_findings_escaped() -> None:
    finding = {
        "check": "K2", "confidence": "medium", "subject": "lib.f", "message": "<x>",
        "evidence": [
            {"ref": "lib.f", "section_id": "5ec710", "breadcrumb": "lib > F", "quote": "x is <int>"}
        ],
    }  # fmt: skip
    unreviewed = {**finding, "confidence": "low", "message": "not reviewed yet"}
    page = render_results_report(sample(), [finding, unreviewed])
    assert "not reviewed yet" not in page  # SPEC §6.5
    assert "lib &gt; F" in page and "5ec710" not in page  # section_id is a hash
    assert "<script" not in page
    assert "Results per level" in page and "Worst sections" in page
    assert "6 answers, highest level first." in page  # the sample's failed answers
    assert "/#/runs/20261202T1000Z-urllib3-ab12/results?section=700a3c199769b228&amp;model=" in page
    assert "&lt;x&gt;" in page and "x is &lt;int&gt;" in page
    assert "No findings for this run" in render_results_report(sample())


def model_score(model: str, z: float | None, **per_level: float) -> dict[str, Any]:
    return {
        "model": model,
        "mode": "base",
        "provider": "groq",
        "e": None if z is None else z / 10,
        "se": None if z is None else 0.1,
        "z": z,
        "per_level": per_level,
        "count_a": 12 if z is not None else 0,
        "count_b": 3 if z is not None else 0,
    }


def score_view(**changes: Any) -> dict[str, Any]:
    view: dict[str, Any] = {
        "state": "scored",
        "score": 12,
        "z": -1.2,
        "threshold": 5,
        "capped_by": None,
        "hard": True,
        "fails": False,
        "warning": False,
        "removed": 0,
        "baseline_items": 100,
        "removed_warning": False,
        "scoring_version": 1,
        "models": [
            model_score("model-a", -1.2, L0=0.0, L1=0.0, L2=-0.1, L3=-0.45),
            model_score("model-b", 0.4, L0=0.0, L1=0.02, L2=0.0, L3=0.0),
        ],
    }
    return view | changes


def test_score_block_breaks_down_each_model_and_level() -> None:
    comment = render_results_comment(sample(), WEB, score=score_view())
    head, _, rest = comment.partition(VERDICT_SLOT)
    assert "**Docs score 12 / 100: worse than 88 % of typical PRs (fails below 5) · " \
        "uncalibrated**" in head  # fmt: skip
    assert (
        "model-a  z =  −1.2   L3 −0.45 · L2 −0.10 · L1 0.00 · L0 0.00   (A: 12 items, B: 3)  "
        "uncalibrated" in head
    )
    assert "model-b  z =   0.4   L3 0.00 · L2 0.00 · L1 0.02 · L0 0.00" in head
    assert "−0.00" not in comment and "removed" not in comment and "only warns" not in comment
    assert "Docs score" not in render_results_comment(sample(), WEB)
    assert render_score_comment(score_view(score=70))[0].startswith(
        "**Docs score 70 / 100: better than 70 % of typical PRs"
    )


def test_a_failing_score_warns_only_and_the_guard_names_the_model() -> None:
    failing = score_view(score=2, fails=True, warning=True)
    assert render_score_comment(failing)[0] == (
        "**✗ Docs score 2 / 100: worse than 98 % of typical PRs (fails below 5) · "
        "uncalibrated · warn only until the backtest**"
    )
    models = [model_score("model-a", -5.0, L3=-0.9), model_score("model-b", 1.0, L3=0.1)]
    capped = score_view(score=4, fails=True, warning=True, capped_by="model-a", models=models)
    assert render_score_comment(capped)[0].startswith(
        "**✗ Docs score 4 / 100: capped, model-a dropped (z = −5.0) (fails below 5)"
    )


def test_score_without_touched_items_removed_items_and_one_model() -> None:
    models = [model_score("model-a", -0.5, L3=-0.1), model_score("model-b", None)]
    block = render_score_comment(
        score_view(models=models, hard=False, removed=30, removed_warning=True)
    )
    assert "model-b  no touched item" in block
    assert (
        "removed: 30 items (gone with their docs, not scored); warning: over 20 % of the "
        "baseline's 100 items, so the score covers much less of the docs" in block
    )
    assert "Fewer than 2 models have a z, so the score only warns." in block
    assert "warning" not in "\n".join(render_score_comment(score_view(removed=1)))


def test_no_score_is_one_line_and_main_runs_show_nothing() -> None:
    assert render_score_comment({"state": "no-baseline"}) == [
        "**No docs score: no main run of the base commit**"
    ]
    untouched = score_view(state="no-touched-item", score=None, z=None, models=[])
    assert render_score_comment(untouched) == ["**No docs score: no item to score**"]
    assert render_score_comment({"state": "failed"}) == ["**No docs score: the score step failed**"]
    assert render_score_comment({"state": "not-a-pr"}) == []
    assert render_score_comment(None) == []


def test_score_texts_for_the_web_are_the_comments_sentences(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = score_view(score=2, fails=True, warning=True, hard=False, removed=1)
    texts = score_texts(failing)
    assert texts["headline"] == render_score_comment(failing)[0].strip("*")
    assert texts["notes"] == [
        "removed: 1 item (gone with their docs, not scored)",
        "Fewer than 2 models have a z, so the score only warns.",
    ]
    assert texts["gate"] == (
        "A score below 5 is a warning, not a failed check, until the backtest of the score is done."
    )
    monkeypatch.setattr(scoring_groups, "WARN_ONLY", False)
    assert score_texts(score_view())["gate"] == "A score below 5 fails the check."
    one_model = "A score below 5 only warns: fewer than 2 models have a z."
    assert score_texts(failing)["gate"] == one_model
    assert score_texts({"state": "pending"}) == {
        "headline": "No docs score yet: the run is not scored yet", "notes": [], "gate": None,
    }  # fmt: skip
    assert score_texts({"state": "no-baseline"})["headline"] == (
        "No docs score: no main run of the base commit"
    )


def test_report_has_the_score_table() -> None:
    page = render_results_report(sample(), score=score_view(removed=2))
    assert "<h2>Docs score</h2>" in page
    assert "Docs score 12 / 100: worse than 88 % of typical PRs" in page
    assert "<tr><td><code>model-a</code><td class=num>−1.2<td class=num>−0.45" in page
    assert "removed: 2 items" in page
    assert "Docs score" not in render_results_report(sample())


def test_report_shows_the_cost_by_role() -> None:
    cost = RunCost(
        (
            RoleCost("decision", 2, Decimal("0.031"), 0),
            RoleCost("model-under-test", 5, Decimal(0), 5),
        ),
        reused=120,
        saved_usd=Decimal("0.012"),
        reused_unpriced=0,
    )
    page = render_results_report(sample(), cost=cost)
    assert "Cost of this run" in page
    assert "$0.031 + 5 calls without a price (120 answers reused)" in page
    assert "<td>model-under-test<td class=num>5<td class=num>unknown (5 without a price)" in page
    assert "<td>reused answers (saved)<td class=num>120<td class=num>$0.012" in page
    assert "Cost of this run" not in render_results_report(sample())
    assert "without a price is not free" in page
    empty = render_results_report(sample(), cost=EMPTY)
    assert "sent no LLM calls" in empty and "not free" not in empty


def test_without_a_touched_item_removed_items_are_still_shown() -> None:
    deleted = score_view(
        state="no-touched-item", score=None, z=None, hard=False, models=[],
        removed=40, baseline_items=60, removed_warning=True,
    )  # fmt: skip
    block = "\n".join(render_score_comment(deleted))
    assert "No docs score: no item to score" in block
    assert "removed: 40 items" in block and "over 20 % of the baseline's 60 items" in block
    assert "Fewer than 2 models" not in block
    page = render_results_report(sample(), score=deleted)
    assert "no item to score" in page and "removed: 40 items" in page


def test_scores_0_and_100_are_more_than_99_percent() -> None:
    assert render_score_comment(score_view(score=0))[0].startswith(
        "**Docs score 0 / 100: worse than more than 99 % of typical PRs"
    )
    assert render_score_comment(score_view(score=100))[0].startswith(
        "**Docs score 100 / 100: better than more than 99 % of typical PRs"
    )
    assert "worse than 99 % of typical PRs" in render_score_comment(score_view(score=1))[0]
