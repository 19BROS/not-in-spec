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
where it stopped: a main run with the model's point is done. A run counts as answered only when
the model ended `done` in it, so a stopped replay is asked again, never scored from part of its
answers. A model that stops (quota, the provider is down) waits and tries again; a model that is
unavailable (a cost cap, the proxy refused it) and an error are retried with a backoff and fail
the job after 5 attempts. The job stops at its own cost cap (`NOTINSPEC_REPLAY_COST_CAP_USD`,
`spent_usd`). Nothing here touches a normal run: the worker calls `run_one` on its own timer,
only while no run is waiting, and catches everything.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from sqlalchemy import Engine, exists, func, or_, select, text
from sqlalchemy.orm import Session

from notinspec.db import models
from notinspec.db.baseline import MAIN_TRIGGERS
from notinspec.db.calibration import steps
from notinspec.db.hosted_score import store_replay_step
from notinspec.runner.executor import CALL_ROLE
from notinspec.scoring import SCORING_VERSION, WINDOW
from notinspec.scoring_groups import SCORED_MODES

log = logging.getLogger(__name__)

MAX_RUNS = 100  # §5.2: main runs a replay looks at
TARGET_STEPS = WINDOW  # §5.2: a full calibration window
RUNS_PER_PASS = 5  # main runs one pass replays before it lets the worker go on
MAX_ATTEMPTS = 5
RETRY = timedelta(minutes=15)  # after a stop; an error waits this times its attempt
LOCK_SPACE = 0x4E4A << 48  # advisory locks of replay jobs; runs use 0x4E49
REPLAY_COST_CAP_ENV = "NOTINSPEC_REPLAY_COST_CAP_USD"
REPLAY_COST_CAP_USD = 2.0  # what one job may spend on a paid model, over all its main runs


def replay_cost_cap(value: str | None) -> float:
    """`NOTINSPEC_REPLAY_COST_CAP_USD`: dollars per replay job; empty means 2."""
    if value is None or not value.strip():
        return REPLAY_COST_CAP_USD
    try:
        cap = float(value)
    except ValueError:
        cap = 0.0
    if not cap > 0 or cap == float("inf"):
        raise ValueError(f"{REPLAY_COST_CAP_ENV} must be a positive number, got {value!r}")
    return cap


class Replayer(Protocol):
    """`HostedEvaluation.replay`: ask `model` a finished run's items; True only when the model
    ended `done` there. `budget_usd`: what the job may still spend."""

    def replay(
        self, run_id: str, folder: Path, model: str, *, budget_usd: float | None = None
    ) -> bool: ...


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
        cost_cap_usd: float = REPLAY_COST_CAP_USD,
        busy: Callable[[], bool] = lambda: False,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.engine = engine
        self.replayer = replayer
        self.runs_dir = runs_dir
        self.runs_per_pass = runs_per_pass
        self.cost_cap_usd = cost_cap_usd
        # True while a run waits in the queue: the pass ends before its next replay
        self.busy = busy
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
            return self._attempt(job_id, f"{type(error).__name__}: {error}")

    def _attempt(self, job_id: int, detail: str, looked: int = 0) -> Pass:
        """A failed attempt (an error, an unavailable model): back off, fail after 5."""
        with Session(self.engine) as session, session.begin():
            job = session.get_one(models.CalibrationReplay, job_id)
            job.attempts += 1
            job.detail = detail[:500]
            job.runs = max(job.runs, looked)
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
            if replayed >= self.runs_per_pass or self.busy():
                return self._progress(job_id, slug, model, replayed, looked - 1)
            folders = [self.runs_dir / run.public_id for run in (newer, older)]
            if not all((folder / "ingestion.json").is_file() for folder in folders):
                log.warning("replay of %s: no stored inputs for %s", model, newer.public_id)
                continue  # the pair cannot be replayed; the next one may
            for run, folder in zip((newer, older), folders, strict=True):
                if self._answered(run.id, model):
                    continue
                spent = self._spent(job_id)
                if spent >= self.cost_cap_usd:
                    detail = (
                        f"stopped at the job's cost cap of {self.cost_cap_usd:g} $ "
                        f"({spent:.4f} $ spent; {REPLAY_COST_CAP_ENV} raises it), "
                        f"{self._steps(project_id, model)} steps"
                    )
                    return self._end(job_id, slug, model, replayed, "done", detail, looked - 1)
                if not self._ask(job_id, run, folder, model, self.cost_cap_usd - spent):
                    reason = self._unavailable(run.id, model)
                    if reason is not None:
                        detail = f"{model} unavailable: {reason}"
                        return self._attempt(job_id, detail, looked - 1)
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

    def _ask(
        self, job_id: int, run: models.Run, folder: Path, model: str, budget_usd: float
    ) -> bool:
        """Replay one main run with the model and add what it cost to the job's spend."""
        before = model_spent(self.engine, run.id, model)
        try:
            return self.replayer.replay(run.public_id, folder, model, budget_usd=budget_usd)
        finally:
            cost = model_spent(self.engine, run.id, model) - before
            if cost > 0:
                with Session(self.engine) as session, session.begin():
                    job = session.get_one(models.CalibrationReplay, job_id)
                    job.spent_usd += cost

    def _spent(self, job_id: int) -> float:
        with Session(self.engine) as session:
            return session.get_one(models.CalibrationReplay, job_id).spent_usd

    def _steps(self, project_id: int, model: str) -> int:
        with Session(self.engine) as session:
            return len(steps(session, project_id, [model]).get(model, []))

    def _has_point(self, run_id: int, model: str) -> bool:
        p = models.ScorePoint
        with Session(self.engine) as session:
            found = select(p.id).where(
                p.run_id == run_id, p.model == model, p.scoring_version == SCORING_VERSION
            )
            return session.scalar(found.limit(1)) is not None

    def _answered(self, run_id: int, model: str) -> bool:
        """The model finished in the run (`done`, as `hosted_score.previous_main_run` asks) and
        has its `gold` results there; a stopped or unavailable model is asked again."""
        r, rm = models.Result, models.RunModel
        with Session(self.engine) as session:
            found = select(rm.id).where(
                rm.run_id == run_id,
                rm.model == model,
                rm.state == "done",
                exists().where(r.run_id == run_id, r.model == model, r.mode.in_(SCORED_MODES)),
            )
            return session.scalar(found.limit(1)) is not None

    def _unavailable(self, run_id: int, model: str) -> str | None:
        """Why the model is `unavailable` in the run (a cost cap, the proxy refused it); None
        when it only stopped."""
        rm = models.RunModel
        with Session(self.engine) as session:
            row = session.execute(
                select(rm.state, rm.reason).where(rm.run_id == run_id, rm.model == model)
            ).one_or_none()
        if row is None or row.state != "unavailable":
            return None
        return row.reason or "unavailable"

    def _progress(self, job_id: int, slug: str, model: str, replayed: int, looked: int) -> Pass:
        """The pass did its share (or a run waits); the job stays pending for the next one."""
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


def model_spent(engine: Engine, run_row: int, model: str) -> float:
    """What `model` spent in a run as a model under test, in USD."""
    call = models.LlmCall
    with Session(engine) as session:
        spent = session.scalar(
            select(func.sum(call.cost_usd)).where(
                call.run_id == run_row,
                call.role == CALL_ROLE,
                call.model == model,
                call.cost_usd > 0,
            )
        )
    return float(spent or 0)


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
