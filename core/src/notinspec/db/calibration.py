"""A model's calibration and state on a project, read from the database (SCORING_PLAN §5.2, §9).

A **step** is a `score_point` of a main run (trigger `push` or `workflow_dispatch`) with its
`e` set, in the current scoring version: the main run against the project's previous main run
touched at least one of the model's items. The calibration is derived from the steps, never
stored (`notinspec.scoring.calibration` does the math). States are append-only rows of
`model_state`; a model's state is its latest row.
"""

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from notinspec.db import models
from notinspec.db.baseline import MAIN_TRIGGERS
from notinspec.scoring import CALIBRATED_FROM, SCORING_VERSION, CalibrationStep

CALIBRATING = "calibrating"
ACTIVE = "active"
RETIRED = "retired"


def steps(
    session: Session, project_id: int, names: Collection[str] | None = None
) -> dict[str, list[CalibrationStep]]:
    """Each model's steps on the project, oldest first; only `names` when given."""
    p, r = models.ScorePoint, models.Run
    query = (
        select(p.model, p.run_id, p.e, p.se)
        .join(r, r.id == p.run_id)
        .where(
            r.project_id == project_id,
            r.trigger.in_(MAIN_TRIGGERS),
            p.scoring_version == SCORING_VERSION,
            p.e.is_not(None),
            p.se.is_not(None),
        )
        .order_by(r.id, p.model)
    )
    if names is not None:
        query = query.where(p.model.in_(list(names)))
    out: dict[str, list[CalibrationStep]] = {}
    for model, run_id, e, se in session.execute(query):
        if e is not None and se is not None:  # the query's filter; for the type checker
            out.setdefault(model, []).append(CalibrationStep(run_id, e, se))
    return out


def latest_states(session: Session, project_id: int) -> dict[str, str]:
    """Each model's current state on the project: its latest `model_state` row."""
    s = models.ModelState
    found = session.execute(
        select(s.model, s.state).where(s.project_id == project_id).order_by(s.at, s.id)
    )
    return {model: state for model, state in found}


def update_states(
    session: Session,
    project: models.Project,
    present: Collection[str],
    *,
    retire_others: bool = False,
) -> None:
    """Append the state rows the models' history calls for (SCORING_PLAN §9).

    - a model in `present` without a state, or `retired`, starts `calibrating`;
    - with `calibration: on`, a model with at least 20 steps becomes `active`; with `off`
      (or fewer steps, which only happens after a new scoring version) it goes back to
      `calibrating`;
    - with `retire_others` (a main run: the project's current models), every other model that
      is not `retired` yet becomes `retired`.

    A row is appended only when the state changes.
    """
    current = latest_states(session, project.id)
    counts = {model: len(found) for model, found in steps(session, project.id, present).items()}
    for model in sorted(set(present)):
        state = current.get(model)
        target = CALIBRATING
        if project.calibration == "on" and counts.get(model, 0) >= CALIBRATED_FROM:
            target = ACTIVE
        if state != target:
            session.add(models.ModelState(project_id=project.id, model=model, state=target))
    if retire_others:
        for model, state in sorted(current.items()):
            if model not in present and state != RETIRED:
                session.add(models.ModelState(project_id=project.id, model=model, state=RETIRED))
