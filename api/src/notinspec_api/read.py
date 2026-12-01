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
from notinspec.db.results import DbResultStore, RunNotStarted
from notinspec.diagnosis import with_diagnoses
from notinspec_api.database import engine

router = APIRouter()

_RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,200}")

# The database is down or unreachable. Other SQLAlchemy errors (a missing migration after a
# deploy, a broken query) are bugs: they stay 500s and get logged.
DATABASE_DOWN = (OperationalError, InterfaceError)

type Loader = Callable[[str], results.RunResults]

_JSON = {"content": {"application/json": {}}}
_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown run, or a run with no results yet"},
    422: {"description": "Malformed run ID"},
    503: {"description": "The database is not configured or is down"},
}


def loader(db: Annotated[Engine, Depends(engine)]) -> Loader:
    """Reads a run's results from Postgres; tests replace it."""
    return lambda run_id: DbResultStore(db, run_id).load()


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
        raise HTTPException(503, "the database is temporarily unavailable") from error
    return Response(results.dumps(found), media_type="application/json")
