"""The docs score step of a hosted PR run (SPEC §7.1, docs/SCORING_PLAN.md §12 point 4).

After the evaluation: the run's item groups against its baseline (`run_score_groups`), the
base-mode score of each model and of the PR (`scoring_groups.run_score`), stored once per run
as one `run_score` and a `score_point` per model, all append-only. A model gets a
`calibrating` state the first time it is scored on a project (SCORING_PLAN §9: with
calibration off every model stays there, and calibration is not built yet).

A PR run without a baseline stores nothing; `notinspec.db.reads.run_score` says "no baseline".
Main runs have no score. The worker calls `store_score` and never lets it fail the run.
"""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from notinspec.db import models
from notinspec.db.score_groups import run_score_groups
from notinspec.scoring import SCORING_VERSION
from notinspec.scoring_groups import run_score
from notinspec.scoring_groups import verdict as score_verdict

CALIBRATING = "calibrating"


@dataclass(frozen=True)
class StoredScore:
    """What the step stored or found: `score` None means no baseline (nothing stored)."""

    score: models.RunScore | None
    models: int  # models with a z

    @property
    def verdict(self) -> Literal["pass", "fail"] | None:
        """None without a baseline: the check only warns (SPEC §7)."""
        if self.score is None:
            return None
        return score_verdict(self.score.fails)

    @property
    def detail(self) -> str:
        """The `score` step's detail: `score 34 / 100 · 2 models`, or why there is none."""
        row = self.score
        if row is None:
            return "no score: no baseline"
        if row.score is None:
            return "no score: no touched item"
        detail = f"score {row.score} / 100 · {self.models} model{'s' if self.models != 1 else ''}"
        if row.capped_by is not None:
            detail += f" · capped by {row.capped_by}"
        if row.score < row.threshold:
            detail += f" · below {row.threshold}"
            detail += " (fails)" if score_verdict(row.fails) == "fail" else " (warns only)"
        return detail


def store_score(session: Session, run: models.Run, threshold: int) -> StoredScore:
    """The run's docs score, computed and stored once; a repeated pass gets the stored one.

    The caller holds the run (lock) and commits. `threshold`: the config's
    `thresholds.fail_below_score`.
    """
    stored = session.scalar(select(models.RunScore).where(models.RunScore.run_id == run.id))
    if stored is not None:
        return StoredScore(stored, _scored_models(session, stored))
    groups = run_score_groups(session, run)
    if groups is None:
        return StoredScore(None, 0)
    scored = run_score(groups, threshold)
    found = session.execute(
        select(models.RunModel.model, models.RunModel.provider).where(
            models.RunModel.run_id == run.id
        )
    )
    providers = {model: provider for model, provider in found}
    row = models.RunScore(
        run_id=run.id,
        z=scored.z,
        score=scored.score,
        capped_by=scored.capped_by,
        hard=scored.hard,
        fails=scored.fails,
        threshold=threshold,
        baseline_items=groups.baseline_items,
        models=[
            {"model": m.model, "mode": m.mode, "provider": providers.get(m.model)}
            for m in scored.models
        ],
        scoring_version=SCORING_VERSION,
    )
    session.add(row)
    session.add_all(
        models.ScorePoint(
            run_id=run.id,
            model=m.model,
            mode=m.mode,
            e=m.e,
            se=m.se,
            z=m.z,
            per_level=dict(m.per_level),
            count_a=m.count_a,
            count_b=m.count_b,
            count_removed=groups.removed,  # per run, the same for every model (decided)
            scoring_version=SCORING_VERSION,
        )
        for m in scored.models
    )
    _calibrating(session, run.project_id, [m.model for m in scored.models])
    session.flush()
    return StoredScore(row, sum(m.z is not None for m in scored.models))


def _scored_models(session: Session, score: models.RunScore) -> int:
    """Models with a z among the score's points (its scoring version)."""
    p = models.ScorePoint
    found = select(p.id).where(
        p.run_id == score.run_id,
        p.scoring_version == score.scoring_version,
        p.z.is_not(None),
    )
    return len(session.scalars(found).all())


def _calibrating(session: Session, project_id: int, names: list[str]) -> None:
    """A `calibrating` row for each model whose latest state is another one, or none yet."""
    s = models.ModelState
    for name in names:
        latest = session.scalar(
            select(s.state)
            .where(s.project_id == project_id, s.model == name)
            .order_by(s.at.desc(), s.id.desc())
            .limit(1)
        )
        if latest != CALIBRATING:
            session.add(models.ModelState(project_id=project_id, model=name, state=CALIBRATING))
