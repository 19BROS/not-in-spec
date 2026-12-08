"""The `score` step's detail and verdict (`notinspec.db.hosted_score`), without a database."""

import pytest

from notinspec.db import models
from notinspec.db.hosted_score import StoredScore


def row(score: int | None, *, fails: bool = False, capped_by: str | None = None):
    return models.RunScore(
        z=None if score is None else 0.0, score=score, capped_by=capped_by, hard=True,
        fails=fails, threshold=5, models=[], scoring_version=1,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("stored", "detail", "verdict"),
    [
        (StoredScore(None, 0), "no score: no baseline", None),
        (StoredScore(row(None), 0), "no score: no touched item", "pass"),
        (StoredScore(row(34), 2), "score 34 / 100 · 2 models", "pass"),
        (StoredScore(row(50), 1), "score 50 / 100 · 1 model", "pass"),
        (
            StoredScore(row(4, fails=True, capped_by="m-a"), 2),
            "score 4 / 100 · 2 models · capped by m-a · below 5 (warns only)",
            "pass",  # WARN_ONLY: a failing score passes, with the warning
        ),
    ],
)
def test_detail_and_verdict(stored, detail, verdict) -> None:
    assert (stored.detail, stored.verdict) == (detail, verdict)


def test_a_failing_score_fails_the_run_once_scores_may_fail(monkeypatch) -> None:
    from notinspec import scoring_groups

    monkeypatch.setattr(scoring_groups, "WARN_ONLY", False)
    stored = StoredScore(row(2, fails=True), 2)
    assert stored.verdict == "fail"
    assert stored.detail == "score 2 / 100 · 2 models · below 5 (fails)"
