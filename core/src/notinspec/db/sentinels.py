"""Sentinel items of a main run (docs/SCORING_PLAN.md §8.2), with `calibration: on`.

After a main run's calibration step, each of its models is asked 20 fixed untouched items again,
without reuse (`HostedEvaluation.ask_sentinels`). The result is stored as a `sentinel_point`
(append-only, once per run and model) with its z against the model's earlier points
(`notinspec.sentinel`); below −3 an alert goes out (`notinspec.alerts`). Only an alert: the
model is not moved back to base mode.

**Untouched** here: the item's first answer in `gold` (paraphrase 0, repeat 0) has the same
request as in the previous main run, so the docs it saw did not change. Without a previous main
run every answered item is a candidate. L2 items are left out (they need NLI).
"""

from collections import defaultdict
from pathlib import Path
from typing import Protocol, runtime_checkable

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from notinspec.alerts import Alerts
from notinspec.db import models
from notinspec.sentinel import SENTINEL_ITEMS, alerts, choose, sentinel_z


@runtime_checkable
class SentinelAsker(Protocol):
    """`HostedEvaluation.ask_sentinels`."""

    def ask_sentinels(
        self, run_id: str, folder: Path, picks: dict[str, list[str]]
    ) -> dict[str, list[float]]: ...


def _first_answers(session: Session, run_id: int) -> dict[tuple[str, str], tuple[str, bool]]:
    """(item, model) → (prompt hash, counted) of the item's first `gold` answer in the run."""
    t, r = models.TestItem, models.Result
    found = session.execute(
        select(t.identity_key, r.model, r.prompt_hash, r.status, r.score, r.error_category)
        .join(t, t.id == r.test_item_id)
        .where(
            r.run_id == run_id,
            r.mode == "gold",
            r.paraphrase == 0,
            r.repeat == 0,
            t.level != "L2",
            r.prompt_hash.is_not(None),
        )
    )
    out: dict[tuple[str, str], tuple[str, bool]] = {}
    for key, model, prompt_hash, status, score, category in found:
        counted = status == "evaluated" and score is not None and category != "unclear"
        out[key, model] = (prompt_hash or "", counted)
    return out


def sentinel_picks(
    session: Session, run: models.Run, previous: models.Run | None
) -> dict[str, list[str]]:
    """Each model's sentinel items in `run`: counted, untouched since `previous`."""
    now = _first_answers(session, run.id)
    before = _first_answers(session, previous.id) if previous is not None else None
    candidates: dict[str, list[str]] = defaultdict(list)
    for (key, model), (prompt_hash, counted) in now.items():
        if not counted:
            continue
        if before is not None and before.get((key, model), ("", False))[0] != prompt_hash:
            continue
        candidates[model].append(key)
    return {model: choose(keys, SENTINEL_ITEMS) for model, keys in sorted(candidates.items())}


def _history(session: Session, project_id: int, run_id: int, model: str) -> list[float]:
    s, r = models.SentinelPoint, models.Run
    return list(
        session.scalars(
            select(s.share)
            .join(r, r.id == s.run_id)
            .where(r.project_id == project_id, r.id < run_id, s.model == model)
            .order_by(r.id)
        )
    )


def store_sentinels(
    engine: Engine,
    run_id: int,
    folder: Path,
    asker: SentinelAsker,
    previous: models.Run | None,
    sender: Alerts | None = None,
) -> str:
    """Ask, store and judge the run's sentinel items; the detail for the run's `score` step.
    A run that has its points already asks nothing."""
    with Session(engine) as session:
        run = session.get_one(models.Run, run_id)
        project = session.get_one(models.Project, run.project_id)
        public_id, slug = run.public_id, project.slug
        if session.scalar(
            select(models.SentinelPoint.id).where(models.SentinelPoint.run_id == run_id).limit(1)
        ):
            return "sentinels already stored"
        picks = sentinel_picks(session, run, previous)
    picks = {model: keys for model, keys in picks.items() if keys}
    if not picks:
        return "no sentinel item"
    scores = asker.ask_sentinels(public_id, folder, picks)
    drifted: list[str] = []
    with Session(engine) as session, session.begin():
        for model, found in sorted(scores.items()):
            if not found:
                continue
            correct = sum(found)
            z = sentinel_z(_history(session, project.id, run_id, model), correct, len(found))
            alert = alerts(z)
            session.add(
                models.SentinelPoint(
                    run_id=run_id,
                    model=model,
                    items=len(found),
                    correct=correct,
                    share=correct / len(found),
                    z=z,
                    alert=alert,
                )
            )
            if alert and z is not None:
                drifted.append(model)
                if sender is not None:
                    sender.send(
                        f"Model drift on {slug}: {model} got {correct / len(found):.0%} of its "
                        f"{len(found)} sentinel items at main run {public_id} (z = {z:.1f}). "
                        "The model behind the name may have changed at the provider."
                    )
    detail = f"sentinels: {len(scores)} model{'s' if len(scores) != 1 else ''}"
    if drifted:
        detail += f", drift: {', '.join(drifted)}"
    return detail
