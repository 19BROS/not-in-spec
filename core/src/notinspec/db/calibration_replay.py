"""The worker's replay job of a new model (docs/SCORING_PLAN.md §5.2, UC3).

A model new to a project with `calibration: on` has no history, so its PR scores stay in base
mode until it has 20 steps. The job gives it a history: it replays the project's main runs,
newest first, from their stored inputs (the run folder's ingestion.json; no Sphinx build). Each
main run is asked with the model (`HostedEvaluation.replay`, its results added to that run) and
treated as a PR against the main run before it (`hosted_score.store_replay_step`), until the
model has 30 steps or 100 main runs were looked at. Answers to the same requests are reused, so
a step costs only the items whose request changed since the run after it.

Jobs are rows of `calibration_replay` (`db.calibration.request_replay` asks for one). Each pass
does at most a few main runs, so it never holds the worker for long, and the next pass goes on
where it stopped: a main run with the model's point is done. A model that stops (quota, the
provider is down) waits and tries again; an error is retried with a backoff and fails the job
after 5 attempts. Nothing here touches a normal run: the worker calls `run_one` on its own timer
and catches everything.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from sqlalchemy import Engine, exists, or_, select, text
from sqlalchemy.orm import Session

from notinspec.db import models
from notinspec.db.baseline import MAIN_TRIGGERS
from notinspec.db.calibration import steps
from notinspec.db.hosted_score import store_replay_step
from notinspec.scoring import WINDOW
from notinspec.scoring_groups import SCORED_MODES

log = logging.getLogger(__name__)

MAX_RUNS = 100  # §5.2: main runs a replay looks at
TARGET_STEPS = WINDOW  # §5.2: a full calibration window
RUNS_PER_PASS = 5  # main runs one pass replays before it lets the worker go on
MAX_ATTEMPTS = 5
RETRY = timedelta(minutes=15)  # after a stop; an error waits this times its attempt
LOCK_SPACE = 0x4E4A << 48  # advisory locks of replay jobs; runs use 0x4E49


class Replayer(Protocol):
    """`HostedEvaluation.replay`: ask `model` a finished run's items; False when it stopped."""

    def replay(self, run_id: str, folder: Path, model: str) -> bool: ...


@dataclass(frozen=True)
class Pass:
    """What one pass did: the job, the main runs it stored a point for, and its state."""

    project: str
    model: str
    replayed: int
    status: str
    detail: str


class CalibrationReplay:
    def __init__(
        self,
        engine: Engine,
        replayer: Replayer,
        runs_dir: Path,
        *,
        runs_per_pass: int = RUNS_PER_PASS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.engine = engine
        self.replayer = replayer
        self.runs_dir = runs_dir
        self.runs_per_pass = runs_per_pass
        self._clock = clock

    def run_one(self) -> Pass | None:
        """One pass of the next due job; None when no job is due (or all are locked)."""
        j = models.CalibrationReplay
        now = self._clock()
        with Session(self.engine) as session:
            due = session.scalars(
                select(j.id)
                .where(j.status == "pending", or_(j.next_at.is_(None), j.next_at <= now))
                .order_by(j.next_at.nulls_first(), j.id)
                .limit(20)
            ).all()
        for job_id in due:
            with self.engine.connect() as connection:
                key = LOCK_SPACE + job_id
                locked = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
                connection.commit()
                if not locked:
                    continue
                try:
                    return self._pass(job_id)
                finally:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                    connection.commit()
        return None

    def _pass(self, job_id: int) -> Pass:
        try:
            return self._replay(job_id)
        except Exception as error:
            log.exception("the calibration replay %s failed", job_id)
            with Session(self.engine) as session, session.begin():
                job = session.get_one(models.CalibrationReplay, job_id)
                job.attempts += 1
                job.detail = f"{type(error).__name__}: {error}"[:500]
                if job.attempts >= MAX_ATTEMPTS:
                    job.status, job.finished_at = "failed", self._clock()
                else:
                    job.next_at = self._clock() + RETRY * job.attempts
                return Pass(
                    session.get_one(models.Project, job.project_id).slug,
                    job.model,
                    0,
                    job.status,
                    job.detail,
                )

    def _replay(self, job_id: int) -> Pass:
        with Session(self.engine) as session:
            job = session.get_one(models.CalibrationReplay, job_id)
            project = session.get_one(models.Project, job.project_id)
            slug, model, project_id = project.slug, job.model, project.id
            calibration = project.calibration
            mains = _main_runs(session, project)
        if calibration != "on":
            return self._end(job_id, slug, model, 0, "done", "calibration is off")
        replayed = 0
        looked = 0
        for newer, older in zip(mains, mains[1:], strict=False):
            looked += 1
            if self._steps(project_id, model) >= TARGET_STEPS:
                break
            if self._has_point(newer.id, model):
                continue
            if replayed >= self.runs_per_pass:
                return self._progress(job_id, slug, model, replayed, looked - 1)
            folders = [self.runs_dir / run.public_id for run in (newer, older)]
            if not all((folder / "ingestion.json").is_file() for folder in folders):
                log.warning("replay of %s: no stored inputs for %s", model, newer.public_id)
                continue  # the pair cannot be replayed; the next one may
            for run, folder in zip((newer, older), folders, strict=True):
                if not self._answered(run.id, model) and not self.replayer.replay(
                    run.public_id, folder, model
                ):
                    return self._stopped(job_id, slug, model, replayed, looked - 1)
            with Session(self.engine) as session, session.begin():
                store_replay_step(
                    session,
                    session.get_one(models.Run, newer.id),
                    session.get_one(models.Run, older.id),
                    model,
                )
            replayed += 1
        found = self._steps(project_id, model)
        detail = f"{found} steps from {looked} main runs"
        return self._end(job_id, slug, model, replayed, "done", detail, looked)

    def _steps(self, project_id: int, model: str) -> int:
        with Session(self.engine) as session:
            return len(steps(session, project_id, [model]).get(model, []))

    def _has_point(self, run_id: int, model: str) -> bool:
        p = models.ScorePoint
        with Session(self.engine) as session:
            return (
                session.scalar(select(p.id).where(p.run_id == run_id, p.model == model).limit(1))
                is not None
            )

    def _answered(self, run_id: int, model: str) -> bool:
        r = models.Result
        with Session(self.engine) as session:
            found = select(r.id).where(
                r.run_id == run_id, r.model == model, r.mode.in_(SCORED_MODES)
            )
            return session.scalar(found.limit(1)) is not None

    def _progress(self, job_id: int, slug: str, model: str, replayed: int, looked: int) -> Pass:
        """The pass did its share; the job stays pending for the next one."""
        detail = f"{replayed} main runs replayed in this pass"
        with Session(self.engine) as session, session.begin():
            job = session.get_one(models.CalibrationReplay, job_id)
            job.runs, job.detail, job.next_at = max(job.runs, looked), detail, None
        return Pass(slug, model, replayed, "pending", detail)

    def _stopped(self, job_id: int, slug: str, model: str, replayed: int, looked: int) -> Pass:
        detail = f"{model} stopped (quota or provider); next try in {RETRY}"
        with Session(self.engine) as session, session.begin():
            job = session.get_one(models.CalibrationReplay, job_id)
            job.runs, job.detail = max(job.runs, looked), detail
            job.next_at = self._clock() + RETRY
        return Pass(slug, model, replayed, "pending", detail)

    def _end(
        self,
        job_id: int,
        slug: str,
        model: str,
        replayed: int,
        status: str,
        detail: str,
        looked: int = 0,
    ) -> Pass:
        with Session(self.engine) as session, session.begin():
            job = session.get_one(models.CalibrationReplay, job_id)
            job.status, job.detail, job.finished_at = status, detail, self._clock()
            job.runs = max(job.runs, looked)
        log.info("calibration replay of %s on %s: %s", model, slug, detail)
        return Pass(slug, model, replayed, status, detail)


def _main_runs(session: Session, project: models.Project) -> list[models.Run]:
    """The project's main runs with stored `gold` results, newest first: at most 100, plus the
    one before the oldest (its pair). On the default branch when the project has one."""
    r, res = models.Run, models.Result
    query = select(r).where(
        r.project_id == project.id,
        r.trigger.in_(MAIN_TRIGGERS),
        r.status == "done",
        r.ingestion_id.is_not(None),
        exists().where(res.run_id == r.id, res.mode.in_(SCORED_MODES)),
    )
    if project.default_branch:
        query = query.where(r.ref == f"refs/heads/{project.default_branch}")
    found = session.scalars(query.order_by(r.id.desc()).limit(MAX_RUNS + 1)).all()
    session.expunge_all()
    return list(found)
