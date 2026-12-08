"""The docs score step of a hosted run (SPEC §7.1, docs/SCORING_PLAN.md §12 points 4 and 6).

**A PR run** (`store_score`): the run's item groups against its baseline (`run_score_groups`),
the score of each model and of the PR (`scoring_groups.run_score`), stored once per run as one
`run_score` and a `score_point` per model, all append-only. With `calibration: off` every
model is in base mode. With `on`, a model with at least 20 calibration steps is calibrated
(SCORING_PLAN §5.2): its z is against the median and spread of its latest 30 steps, the
expectation of its new items comes from the items of those steps' runs, and `ρ̄` comes from
the models' shared steps (§6.1).

**A main run** (`store_step`): the run against the project's previous main run with the same
groups; when it touched at least one item, a `score_point` per model in base mode is a
calibration step (§5.2), and the docs index (§7) reads it. Main runs get no `run_score` and
no verdict.

Both append the models' state changes (`calibration.update_states`, §9). A PR run without a
baseline stores nothing; `notinspec.db.reads.run_score` says "no baseline". The worker calls
both and never lets them fail the run.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from notinspec.db import models
from notinspec.db.baseline import MAIN_TRIGGERS
from notinspec.db.calibration import steps, update_states
from notinspec.db.score_groups import run_references, run_score_groups, score_groups_between
from notinspec.scoring import (
    SCORING_VERSION,
    WINDOW,
    CalibrationStep,
    ModelScore,
    ReferenceItem,
    calibration_stats,
    level_weights,
    mean_value,
    rho,
    score_model,
    window_reference,
)
from notinspec.scoring.score import RHO
from notinspec.scoring_groups import SCORED_MODES, ModelGroups, ScoreGroups, calibrated, run_score
from notinspec.scoring_groups import verdict as score_verdict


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
    project = session.get_one(models.Project, run.project_id)
    history: dict[str, list[CalibrationStep]] = {}
    if project.calibration == "on":
        history = steps(session, project.id, [m.model for m in groups.models])
    scored = run_score(
        groups,
        threshold,
        history=history,
        window_references=_window_references(session, groups, history),
        rho=rho(history) if history else RHO,
    )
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
    _add_points(session, run, run.baseline_run_id, groups, scored.models, history)
    update_states(session, project, [m.model for m in scored.models])
    session.flush()
    return StoredScore(row, sum(m.z is not None for m in scored.models))


def _window_references(
    session: Session, groups: ScoreGroups, history: Mapping[str, Sequence[CalibrationStep]]
) -> dict[str, list[ReferenceItem]]:
    """The reference set of each calibrated model with a new item (§4.2): the model's items in
    the runs of its calibration window. Read only when needed: it is up to 30 runs."""
    wanted = {
        m.model: [step.run_id for step in history[m.model][-WINDOW:]]
        for m in groups.models
        if m.part_b > 0 and calibrated(history.get(m.model, ()))
    }
    if not wanted:
        return {}
    by_run = run_references(session, {run_id for ids in wanted.values() for run_id in ids})
    return {
        model: window_reference([by_run[run_id].get(model, {}) for run_id in ids])
        for model, ids in wanted.items()
    }


def _add_points(
    session: Session,
    run: models.Run,
    previous_run_id: int | None,
    groups: ScoreGroups,
    scores: Sequence[ModelScore],
    history: Mapping[str, Sequence[CalibrationStep]],
) -> None:
    """A `score_point` per model, with what the docs index and the calibration need."""
    weights = level_weights({m.model: m.references for m in groups.models})
    by_model = {m.model: m for m in groups.models}
    for score in scores:
        found = by_model[score.model]
        found_steps = history.get(score.model, ())
        stats = calibration_stats(found_steps) if score.mode == "calibrated" else None
        session.add(
            models.ScorePoint(
                run_id=run.id,
                model=score.model,
                mode=score.mode,
                e=score.e,
                se=score.se,
                z=score.z,
                per_level=dict(score.per_level),
                count_a=score.count_a,
                count_b=score.count_b,
                count_removed=groups.removed,  # per run, the same for every model (decided)
                scoring_version=SCORING_VERSION,
                previous_run_id=previous_run_id,
                items=_answered(found),
                # None: the model was not in the compared run (the index starts it there)
                mean_before=mean_value(found.references, weights) if found.references else None,
                m=stats.m if stats is not None else None,
                s=stats.s if stats is not None else None,
                steps=len(found_steps) if stats is not None else None,
            )
        )


def _answered(groups: ModelGroups) -> int:
    """The model's items with a counted answer in the run: the denominator of the docs index's
    share of touched items (§7)."""
    return groups.untouched + len(groups.outcomes) + groups.unpaired + groups.request_changed


# --- a main run: a calibration step ---------------------------------------------------------


@dataclass(frozen=True)
class StoredStep:
    """What the step of a main run stored or found."""

    previous: models.Run | None  # the latest run compared with; None: nothing to compare with
    points: tuple[models.ScorePoint, ...]  # empty: no step
    later: tuple[str, ...] = ()  # models left out: a later main run already has their step

    @property
    def detail(self) -> str:
        """The `score` step's detail on a main run."""
        later = ""
        if self.later:
            later = f" · {', '.join(self.later)}: a later main run has the step"
        if self.previous is None:
            return f"no calibration step: no earlier main run with answers{later}"
        stepped = [p for p in self.points if p.e is not None]
        if not stepped:
            return f"no calibration step: no item touched since {self.previous.public_id}{later}"
        touched = sum(p.count_a + p.count_b for p in stepped)
        plural = "s" if len(stepped) != 1 else ""
        return (
            f"calibration step · {len(stepped)} model{plural} · {touched} touched items "
            f"since {self.previous.public_id}{later}"
        )


def previous_main_run(session: Session, run: models.Run, model: str) -> models.Run | None:
    """The main run a step of `model` at `run` compares with: the project's latest main run
    before `run` (by run ID, the order the uploads came in) on the same ref that finished
    `done` with its inputs read, where `model` finished (`done`, not `unavailable` or
    `stopped`) and has stored `gold` results. A run where the model has no answers is skipped,
    so its docs change is not lost: the next step of the model spans it."""
    r, res, rm = models.Run, models.Result, models.RunModel
    query = select(r).where(
        r.project_id == run.project_id,
        r.id < run.id,
        r.trigger.in_(MAIN_TRIGGERS),
        r.status == "done",
        r.ingestion_id.is_not(None),
        exists().where(rm.run_id == r.id, rm.model == model, rm.state == "done"),
        exists().where(res.run_id == r.id, res.model == model, res.mode.in_(SCORED_MODES)),
    )
    if run.ref is not None:
        query = query.where(r.ref == run.ref)
    return session.scalar(query.order_by(r.id.desc()).limit(1))


def _later_step(session: Session, run: models.Run, model: str) -> bool:
    """A later main run of the project (by run ID) already has a step point of `model`: it was
    compared with a run before this one, so it spans this run's change (a run that paused and
    finished after a later one). Storing this run's step too would count the change twice."""
    p, r = models.ScorePoint, models.Run
    found = (
        select(p.id)
        .join(r, r.id == p.run_id)
        .where(
            r.project_id == run.project_id,
            r.id > run.id,
            r.trigger.in_(MAIN_TRIGGERS),
            p.model == model,
            p.scoring_version == SCORING_VERSION,
        )
        .limit(1)
    )
    return session.scalar(found) is not None


def store_step(session: Session, run: models.Run) -> StoredStep:
    """A main run's calibration step, computed and stored once (SCORING_PLAN §5.2).

    Per model of the run that finished (`done`): against its previous main run
    (`previous_main_run`, the latest earlier one where the model has answers), with the PR's
    groups. A model that did not finish here has no step at this run, and a model whose step a
    later main run already has (`_later_step`) gets none either. When no model has a touched
    item, nothing is stored (not a step). Otherwise a base-mode `score_point` per compared
    model; one without a touched item gets `e` NULL, which is not a step for it. The run's
    models are the project's models now, so any other model is `retired` (§9). The caller holds
    the run (lock) and commits.
    """
    p = models.ScorePoint
    found = session.execute(
        select(models.RunModel.model, models.RunModel.state).where(models.RunModel.run_id == run.id)
    ).all()
    present = [model for model, _ in found]
    finished = sorted(model for model, state in found if state == "done")
    later = tuple(model for model in finished if _later_step(session, run, model))
    by_previous: dict[int, list[str]] = {}
    runs: dict[int, models.Run] = {}
    for model in finished:
        if model in later:
            continue
        previous = previous_main_run(session, run, model)
        if previous is not None:
            by_previous.setdefault(previous.id, []).append(model)
            runs[previous.id] = previous
    latest = runs[max(runs)] if runs else None
    stored = session.scalars(
        select(p).where(p.run_id == run.id, p.scoring_version == SCORING_VERSION).order_by(p.model)
    ).all()
    if stored:
        return StoredStep(latest, tuple(stored), later)
    project = session.get_one(models.Project, run.project_id)
    compared: list[tuple[models.Run, ScoreGroups, list[ModelScore]]] = []
    for previous_id, names in sorted(by_previous.items()):
        groups = score_groups_between(session, runs[previous_id], run)
        weights = level_weights({m.model: m.references for m in groups.models})
        scores = [
            score_model(m.model, m.outcomes, m.references, weights)
            for m in groups.models
            if m.model in names
        ]
        compared.append((runs[previous_id], groups, scores))
    if any(score.e is not None for _, _, scores in compared for score in scores):
        for previous, groups, scores in compared:
            _add_points(session, run, previous.id, groups, scores, {})
    update_states(session, project, present, retire_others=True)
    session.flush()
    points = session.scalars(
        select(p).where(p.run_id == run.id, p.scoring_version == SCORING_VERSION).order_by(p.model)
    ).all()
    return StoredStep(latest, tuple(points), later)


def _scored_models(session: Session, score: models.RunScore) -> int:
    """Models with a z among the score's points (its scoring version)."""
    p = models.ScorePoint
    found = select(p.id).where(
        p.run_id == score.run_id,
        p.scoring_version == score.scoring_version,
        p.z.is_not(None),
    )
    return len(session.scalars(found).all())


def store_replay_step(
    session: Session, run: models.Run, previous: models.Run, model: str
) -> models.ScorePoint:
    """One model's calibration step at a main run from the replay of a new model
    (SCORING_PLAN §5.2), stored once: `run` against `previous`, with the PR's groups, in base
    mode, beside the run's other points. A model without a touched item (or without answers)
    gets a point with `e` NULL, so the replay knows the run is done. The caller commits."""
    p = models.ScorePoint
    stored = session.scalar(
        select(p).where(p.run_id == run.id, p.model == model, p.scoring_version == SCORING_VERSION)
    )
    if stored is not None:
        return stored
    groups = score_groups_between(session, previous, run)
    found = next((m for m in groups.models if m.model == model), None)
    if found is None:
        point = models.ScorePoint(
            run_id=run.id, model=model, mode="base", e=None, se=None, z=None, per_level={},
            count_a=0, count_b=0, count_removed=groups.removed, scoring_version=SCORING_VERSION,
            previous_run_id=previous.id, items=0,
        )  # fmt: skip
        session.add(point)
    else:
        weights = level_weights({m.model: m.references for m in groups.models})
        score = score_model(found.model, found.outcomes, found.references, weights)
        _add_points(session, run, previous.id, groups, [score], {})
    session.flush()
    return session.scalars(
        select(p).where(p.run_id == run.id, p.model == model, p.scoring_version == SCORING_VERSION)
    ).one()
