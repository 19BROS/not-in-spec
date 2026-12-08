import logging
import os
import threading
from functools import lru_cache
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler

log = logging.getLogger("notinspec.worker")

# `queued_runs` and `calibration_replays` are two APScheduler jobs, so they run in two threads
# of its pool, and both use the one `HostedEvaluation` (and, with NLI_PROVIDER=local, the one
# DeBERTa) of `hosted_worker()`. This lock keeps them apart: a run waits at most for the main
# run a replay is asking, and the replay only starts, and only goes on, while no run waits.
EVALUATION_LOCK = threading.Lock()

ANSWERS_PER_ITEM = 3  # notinspec.pipeline.ANSWERS_PER_ITEM, kept here so the import stays lazy


def answers_per_item(value: str | None) -> int:
    """k, the answers of each item in `gold` (`NOTINSPEC_ANSWERS_PER_ITEM`); empty: 3. With 1 a
    run asks each item once in each mode, as before k existed."""
    if value is None or not value.strip():
        return ANSWERS_PER_ITEM
    try:
        k = int(value)
    except ValueError:
        k = 0
    if k < 1:
        raise ValueError(f"NOTINSPEC_ANSWERS_PER_ITEM must be an integer >= 1, got {value!r}")
    return k


def evaluation_models(value: str | None, allowed: frozenset[str] | None) -> tuple[str, ...]:
    """The models under test (`NOTINSPEC_EVALUATION_MODELS`, comma-separated, all on the FIIT
    proxy); empty: (), which means the default three (SPEC §8). A model the proxy may not be
    asked (`allowed`, `FIIT.allowed_models`) is left out with an error in the log, so a typo
    costs that model, not the whole worker."""
    models = tuple(m.strip() for m in (value or "").split(",") if m.strip())
    if refused := [m for m in models if allowed is not None and m not in allowed]:
        log.error(
            "NOTINSPEC_EVALUATION_MODELS: not allowed on the FIIT proxy, left out: %s",
            ", ".join(refused),
        )
    return tuple(m for m in models if m not in refused)


@lru_cache
def hosted_worker():
    from notinspec.alerts import Alerts
    from notinspec.db import database_url, make_engine
    from notinspec.db.hosted import HostedService
    from notinspec.db.hosted_claims import HostedClaims
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.db.hosted_l2 import HostedL2
    from notinspec.db.stores import DbNliStore
    from notinspec.jev import nli_source
    from notinspec.nli import CachedNliSource
    from notinspec.runner import FIIT, ModelClient, OpenAICompatProvider
    from notinspec.runner.budget import EVALUATION_COST_CAP_ENV, cost_cap
    from notinspec.runner.openai_compat import FIIT_MODELS_UNDER_TEST

    engine = make_engine(database_url())
    service = HostedService(
        engine,
        Path(os.environ.get("NOTINSPEC_UPLOADS_DIR", "tmp/uploads")),
        Path(os.environ.get("NOTINSPEC_RUNS_DIR", "tmp/runs")),
        os.environ.get("NOTINSPEC_PUBLIC_URL", "https://147-175-151-17.sslip.io"),
        alerts=Alerts.from_env(),  # NOTINSPEC_SLACK_WEBHOOK_URL; empty: only logged
    )
    claims = l2 = None
    if os.environ.get("NOTINSPEC_HOSTED_CLAIMS") == "1":
        # NLI_PROVIDER: jev (default) or local; the local model is loaded here, once. Scores
        # of earlier runs are reused (SCRUM-105): grounding, the L2 self-check, L2 evaluation
        nli = CachedNliSource(nli_source(), DbNliStore(engine))
        log.info("NLI provider: %s", nli.provider)
        fiit = ModelClient(OpenAICompatProvider.from_env(FIIT), limits=FIIT.limiters())
        claims = HostedClaims(engine, fiit, nli, service.uploads_dir / "calls")
        l2 = HostedL2(fiit, nli)  # the same client and NLI as the claims
    evaluation = None
    if os.environ.get("NOTINSPEC_HOSTED_EVALUATION") == "1":
        cap = os.environ.get("NOTINSPEC_EVALUATION_ITEMS_PER_LEVEL")
        k = answers_per_item(os.environ.get("NOTINSPEC_ANSWERS_PER_ITEM"))
        given = os.environ.get("NOTINSPEC_EVALUATION_MODELS")
        models = evaluation_models(given, FIIT.allowed_models)
        if evaluation_models(given, None) and not models:
            # every model named was refused: no evaluation, but uploads, ingestion and claims go on
            log.error("NOTINSPEC_EVALUATION_MODELS names no allowed model; evaluation is off")
        else:
            log.info("models under test: %s", ", ".join(models or FIIT_MODELS_UNDER_TEST))
            evaluation = HostedEvaluation(
                engine,
                OpenAICompatProvider.from_env(FIIT),
                per_level=int(cap) if cap else None,
                models=models or FIIT_MODELS_UNDER_TEST,
                l2=l2,
                answers_per_item=k,
                cost_cap_usd=cost_cap(os.environ.get(EVALUATION_COST_CAP_ENV)),
            )
    return service, claims, evaluation


def queued_runs() -> None:
    if os.environ.get("NOTINSPEC_UPLOADS_ENABLED") != "1":
        return
    try:
        service, claims, evaluation = hosted_worker()
        with EVALUATION_LOCK:
            run_id = service.work_one(claims, evaluation)
        if run_id:
            log.info("hosted run finished: %s", run_id)
    except Exception:
        log.exception("hosted worker could not process the queue")


def calibration_replays() -> None:
    """One pass of the next due replay job of a new model (docs/SCORING_PLAN.md §5.2). Its own
    timer, only while no run waits (`EVALUATION_LOCK`), so it never holds up the queue for
    more than one main run; an error is only logged."""
    if os.environ.get("NOTINSPEC_UPLOADS_ENABLED") != "1":
        return
    if not EVALUATION_LOCK.acquire(blocking=False):
        return  # a run is being worked on
    try:
        service, _, evaluation = hosted_worker()
        if evaluation is None or service.has_due_runs():
            return
        from notinspec.db.calibration_replay import (
            REPLAY_COST_CAP_ENV,
            CalibrationReplay,
            replay_cost_cap,
        )

        done = CalibrationReplay(
            service.engine,
            evaluation,
            service.runs_dir,
            cost_cap_usd=replay_cost_cap(os.environ.get(REPLAY_COST_CAP_ENV)),
            busy=service.has_due_runs,
        ).run_one()
        if done is not None:
            log.info(
                "calibration replay of %s on %s: %s (%s)",
                done.model,
                done.project,
                done.detail,
                done.status,
            )
    except Exception:
        log.exception("the calibration replay could not run")
    finally:
        EVALUATION_LOCK.release()


def build_scheduler() -> BlockingScheduler:
    # The timer is in memory; queued/running jobs themselves live in PostgreSQL.
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        queued_runs, "interval", seconds=10, id="queued_runs", max_instances=1, coalesce=True
    )
    scheduler.add_job(
        calibration_replays,
        "interval",
        seconds=60,
        id="calibration_replays",
        max_instances=1,
        coalesce=True,
    )
    return scheduler


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    log.info("worker started")
    build_scheduler().start()
