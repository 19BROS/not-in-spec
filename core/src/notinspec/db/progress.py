"""Pipeline steps of a hosted run as the worker goes (`run_step`), for the run progress.

The Action's status and the web's run progress (SPEC §11.1, docs/design screen 2) read them.
Every write is its own short transaction: the web sees a step as soon as it starts, and the long
steps (claims, models) never run inside a transaction. The worker writes the steps through
`Progress`, with its own clock; `steps` reads them back and counts the answers of a running
`models` step live from `result`, so the executor needs no progress hook.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, TypedDict

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from notinspec.db import models

type StepId = Literal["read", "claims", "tests", "models", "score"]

# ids as in run.json where the step is the same (web/src/types.ts StepId)
STEPS: tuple[tuple[StepId, str], ...] = (
    ("read", "Read & chunk, build inventory"),
    ("claims", "Extract & ground claims"),
    ("tests", "Generate tests"),
    ("models", "Run models & evaluate"),
    ("score", "Docs score"),  # a PR run's score, a main run's calibration step; not in run.json
)
_POSITION = {step: position for position, (step, _) in enumerate(STEPS)}
_LABEL = dict(STEPS)


class StepView(TypedDict):
    id: str
    label: str
    status: str  # pending | running | done | failed | skipped
    detail: str | None
    done: int | None  # with `total`: answers so far of the `models` step
    total: int | None
    started_at: str | None  # ISO 8601, UTC
    finished_at: str | None
    retry_at: str | None  # a running step of a paused run: when the worker goes on


def _now() -> datetime:
    return datetime.now(UTC)


class Progress:
    """Writes the steps of runs, with the worker's clock for their times."""

    def __init__(self, engine: Engine, clock: Callable[[], datetime] = _now) -> None:
        self.engine = engine
        self.clock = clock

    def plan(self, run_id: int, *, skipped: dict[StepId, str]) -> None:
        """All steps of the run as `pending`, once; `skipped` maps a step this worker does not
        run to the reason the web shows. A resumed run keeps the steps it has."""
        with Session(self.engine) as session, session.begin():
            run = session.get_one(models.Run, run_id, with_for_update=True)  # one plan per run
            if session.scalar(select(models.RunStep.id).where(models.RunStep.run_id == run.id)):
                return
            session.add_all(
                models.RunStep(
                    run_id=run_id,
                    position=_POSITION[step],
                    step=step,
                    label=label,
                    status="skipped" if step in skipped else "pending",
                    detail=skipped.get(step),
                )
                for step, label in STEPS
            )

    def start(
        self,
        run_id: int,
        step: StepId,
        *,
        total: int | None = None,
        unless_done: bool = False,
    ) -> None:
        """The step is running. `total`: the answers the `models` step will ask for.
        `unless_done`: a resumed run does not restart a step it finished before."""
        with Session(self.engine) as session, session.begin():
            row = _row(session, run_id, step)
            if unless_done and row.status == "done":
                return
            row.status, row.detail, row.finished_at = "running", None, None
            row.progress_done, row.progress_total = (None, None) if total is None else (0, total)
            row.started_at = row.started_at or self.clock()

    def note(self, run_id: int, step: StepId, detail: str) -> None:
        """A running step says what it waits for (a quota, the NLI model); it stays running."""
        with Session(self.engine) as session, session.begin():
            _row(session, run_id, step).detail = detail

    def finish(
        self,
        run_id: int,
        step: StepId,
        detail: str | None = None,
        *,
        status: Literal["done", "failed", "skipped"] = "done",
        unless_done: bool = False,
    ) -> None:
        """`unless_done`: a resumed run keeps the time a step it finished before ended."""
        with Session(self.engine) as session, session.begin():
            row = _row(session, run_id, step)
            if unless_done and row.status == "done":
                return
            row.status, row.detail = status, detail
            if row.progress_total is not None:
                row.progress_done = _answers(session, run_id)
            row.finished_at = self.clock()

    def close(self, run_id: int) -> None:
        """The run is done: a step still running is done too (a worker that writes no steps)."""
        self._end_running(run_id, "done", None)

    def fail_running(self, run_id: int, detail: str | None) -> None:
        """The run stopped with an error: its running step failed."""
        self._end_running(run_id, "failed", detail)

    def _end_running(self, run_id: int, status: str, detail: str | None) -> None:
        with Session(self.engine) as session, session.begin():
            rows = session.scalars(
                select(models.RunStep)
                .where(models.RunStep.run_id == run_id, models.RunStep.status == "running")
                .with_for_update()
            ).all()
            for row in rows:
                row.status, row.finished_at = status, self.clock()
                if detail is not None:
                    row.detail = detail
                if row.progress_total is not None:
                    row.progress_done = _answers(session, run_id)


def steps(session: Session, run_id: int) -> list[StepView]:
    """The run's steps in order; empty for a run no worker has picked yet."""
    run = session.get_one(models.Run, run_id)
    paused_until = run.evaluation_retry_at if run.status == "running" else None
    rows = session.scalars(
        select(models.RunStep)
        .where(models.RunStep.run_id == run_id)
        .order_by(models.RunStep.position)
    ).all()
    out: list[StepView] = []
    for row in rows:
        done = row.progress_done
        if row.status == "running" and row.progress_total is not None:
            done = _answers(session, run_id)
        out.append(
            {
                "id": row.step,
                "label": row.label,
                "status": row.status,
                "detail": row.detail,
                "done": done,
                "total": row.progress_total,
                "started_at": _utc(row.started_at),
                "finished_at": _utc(row.finished_at),
                "retry_at": _utc(paused_until) if row.status == "running" else None,
            }
        )
    return out


def paused_detail(retry_at: datetime) -> str:
    """The detail of the running step of a paused run; the web formats `retry_at` itself."""
    return f"Paused, the worker retries at {retry_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def answer_reuse(session: Session, run_id: int) -> tuple[int, int]:
    """(answers, reused) of a run: its results with an answer, and those whose raw response is
    an earlier run's call (`DbResponseCache`, SCRUM-105)."""
    r, c = models.Result, models.LlmCall
    answers = session.scalar(
        select(func.count()).select_from(r).where(r.run_id == run_id, r.prompt_hash.is_not(None))
    )
    reused = session.scalar(
        select(func.count())
        .select_from(r)
        .join(c, c.id == r.llm_call_id)
        .where(r.run_id == run_id, c.run_id.is_distinct_from(r.run_id))
    )
    return answers or 0, reused or 0


def answers_detail(answers: int, reused: int) -> str:
    """The `models` step's detail: `60 answers · 58 reused · 2 new`."""
    return f"{answers} answers · {reused} reused · {answers - reused} new"


def _row(session: Session, run_id: int, step: StepId) -> models.RunStep:
    row = session.scalar(
        select(models.RunStep)
        .where(models.RunStep.run_id == run_id, models.RunStep.step == step)
        .with_for_update()
    )
    if row is None:  # a run planned before this step existed
        row = models.RunStep(
            run_id=run_id,
            position=_POSITION[step],
            step=step,
            label=_LABEL[step],
            status="pending",
        )
        session.add(row)
    return row


def _answers(session: Session, run_id: int) -> int:
    count = select(func.count()).select_from(models.Result).where(models.Result.run_id == run_id)
    return session.scalar(count) or 0


def _utc(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()
