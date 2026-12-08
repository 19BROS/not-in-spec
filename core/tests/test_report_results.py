"""The PR comment block and the HTML report of an evaluated run (SCRUM-42)."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from notinspec import results
from notinspec.cost import EMPTY, RoleCost, RunCost
from notinspec.report import (
    VERDICT_SLOT,
    render_results_comment,
    render_results_report,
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
