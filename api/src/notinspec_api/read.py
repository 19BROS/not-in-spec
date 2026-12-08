"""Read API for the web UI (SPEC §9): thin HTTP over core's database reads.

Not behind the uploads switch: the web reads what is in Postgres whether or not this
instance accepts uploads.
"""

import re
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import Engine
from sqlalchemy.exc import InterfaceError, OperationalError

from notinspec import results
from notinspec.db import reads
from notinspec.db.results import DbResultStore, RunNotStarted
from notinspec.diagnosis import with_diagnoses
from notinspec.report import render_results_report
from notinspec_api.database import engine

router = APIRouter()

_RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,200}")
# a project's slug is its `project:` (one line, no '>', notinspec.config)
_SLUG = re.compile(r"[^\x00-\x1f\x7f>]{1,200}")

# The report shows text of the uploaded docs on our own origin. It is escaped; this also keeps a
# missed escape from running a script. The report needs only its inline style.
REPORT_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
}

# The database is down or unreachable. Other SQLAlchemy errors (a missing migration after a
# deploy, a broken query) are bugs: they stay 500s and get logged.
DATABASE_DOWN = (OperationalError, InterfaceError)

type Loader = Callable[[str], results.RunResults]

_JSON = {"content": {"application/json": {}}}
_DOWN: dict[int | str, dict[str, Any]] = {
    503: {"description": "The database is not configured or is down"},
}
_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown run, or a run with no results yet"},
    422: {"description": "Malformed run ID"},
    **_DOWN,
}


def loader(db: Annotated[Engine, Depends(engine)]) -> Loader:
    """Reads a run's results from Postgres; tests replace it."""
    return lambda run_id: DbResultStore(db, run_id).load()


def _unavailable() -> HTTPException:
    return HTTPException(503, "the database is temporarily unavailable")


@router.get("/runs", responses={**_DOWN})
def run_list(db: Annotated[Engine, Depends(engine)]) -> list[reads.RunSummary]:
    """The newest runs in the database, newest first (`notinspec.db.reads.runs`)."""
    try:
        return reads.runs(db)
    except DATABASE_DOWN as error:
        raise _unavailable() from error


@router.get(
    "/runs/{run_id}/run.json",
    responses={
        200: {"description": "The run's run.json", **_JSON},
        404: {"description": "Unknown run, or a run with no run.json yet"},
        422: {"description": "Malformed run ID"},
        **_DOWN,
    },
)
def run_document(run_id: str, db: Annotated[Engine, Depends(engine)]) -> Response:
    """The run's run.json (the dashboard's data), as the pipeline wrote it."""
    if not _RUN_ID.fullmatch(run_id):
        raise HTTPException(422, "bad run id")
    try:
        found = reads.run_document(db, run_id)
    except DATABASE_DOWN as error:
        raise _unavailable() from error
    if found is None:
        raise HTTPException(404, "run not found, or it has no run.json yet")
    return Response(found, media_type="application/json")


@router.get(
    "/runs/{run_id}/findings",
    responses={
        404: {"description": "Unknown run"},
        422: {"description": "Malformed run ID"},
        **_DOWN,
    },
)
def run_findings(run_id: str, db: Annotated[Engine, Depends(engine)]) -> list[reads.FindingView]:
    """The run's cross-check findings (`notinspec.db.reads.findings`), most trusted first, without
    the `low` ones: they wait for our team's review (SPEC §6.5) and this endpoint is public.
    Empty when its checks found nothing or did not run."""
    if not _RUN_ID.fullmatch(run_id):
        raise HTTPException(422, "bad run id")
    try:
        found = reads.findings(db, run_id)
    except DATABASE_DOWN as error:
        raise _unavailable() from error
    if found is None:
        raise HTTPException(404, "run not found")
    return found


@router.get(
    "/runs/{run_id}/cost",
    responses={
        404: {"description": "Unknown run"},
        422: {"description": "Malformed run ID"},
        **_DOWN,
    },
)
def run_cost(run_id: str, db: Annotated[Engine, Depends(engine)]) -> dict[str, Any]:
    """What the run cost (`notinspec.db.cost`): its new LLM calls by role, the unpriced ones
    apart, and the answers it reused with what they cost before. Computed on read."""
    if not _RUN_ID.fullmatch(run_id):
        raise HTTPException(422, "bad run id")
    try:
        found = reads.run_cost(db, run_id)
    except DATABASE_DOWN as error:
        raise _unavailable() from error
    if found is None:
        raise HTTPException(404, "run not found")
    return found.as_json()


@router.get(
    "/runs/{run_id}/results",
    responses={200: {"description": "notinspec-run-results v1", **_JSON}, **_ERRORS},
)
def run_results(run_id: str, load: Annotated[Loader, Depends(loader)]) -> Response:
    """The run's results (`notinspec.results`, schema "notinspec-run-results"): levels, models,
    items and results, with the per level × model × mode summaries derived on read."""
    if not _RUN_ID.fullmatch(run_id):
        raise HTTPException(422, "bad run id")
    try:
        found = with_diagnoses(load(run_id))
    except RunNotStarted as error:  # a LookupError too, so before the next branch
        raise HTTPException(404, "the run has no results yet") from error
    except LookupError as error:
        raise HTTPException(404, "run not found") from error
    except DATABASE_DOWN as error:
        raise _unavailable() from error
    return Response(results.dumps(found), media_type="application/json")


@router.get(
    "/runs/{run_id}/report.html",
    responses={
        200: {"description": "The run's HTML report", "content": {"text/html": {}}},
        **_ERRORS,
    },
)
def run_report(
    run_id: str,
    load: Annotated[Loader, Depends(loader)],
    db: Annotated[Engine, Depends(engine)],
) -> Response:
    """The run's HTML report (`notinspec.report.render_results_report`): results per level,
    worst sections, failed answers, findings and the run's cost by role. Built on read, so it
    is always current."""
    if not _RUN_ID.fullmatch(run_id):
        raise HTTPException(422, "bad run id")
    try:
        found = load(run_id)
        findings = reads.findings(db, run_id) or []
        score = reads.run_score(db, run_id)
        cost = reads.run_cost(db, run_id)
    except RunNotStarted as error:
        raise HTTPException(404, "the run has no results yet") from error
    except LookupError as error:
        raise HTTPException(404, "run not found") from error
    except DATABASE_DOWN as error:
        raise _unavailable() from error
    return Response(
        render_results_report(found, findings, cost=cost, score=score),
        media_type="text/html",
        headers=REPORT_HEADERS,
    )


@router.get(
    "/projects/{slug}/score-history",
    responses={
        404: {"description": "Unknown project"},
        422: {"description": "Malformed project slug"},
        **_DOWN,
    },
)
def score_history(slug: str, db: Annotated[Engine, Depends(engine)]) -> Any:
    """The project's docs index over time and its PR scores with the CUSUM, and each model's
    state (`notinspec.db.reads.score_history`, SCORING_PLAN §7–§9), for the History screen."""
    if not _SLUG.fullmatch(slug):
        raise HTTPException(422, "bad project slug")
    try:
        found = reads.score_history(db, slug)
    except DATABASE_DOWN as error:
        raise _unavailable() from error
    if found is None:
        raise HTTPException(404, "project not found")
    return found
