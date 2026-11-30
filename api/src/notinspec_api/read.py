"""Read API for the web UI (SPEC §9): thin HTTP over core's database reads.

Not behind the uploads switch: the web reads what is in Postgres whether or not this
instance accepts uploads.
"""

import re
from collections.abc import Callable
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from notinspec import results
from notinspec.db import DatabaseUrlError, database_url, make_engine
from notinspec.db.results import DbResultStore

router = APIRouter()

_RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,200}")

type Loader = Callable[[str], results.RunResults]


@lru_cache
def _engine() -> Engine:
    return make_engine(database_url())


def engine() -> Engine:
    """The engine on DATABASE_URL, one per process; 503 while it is not set."""
    try:
        return _engine()
    except DatabaseUrlError as error:
        raise HTTPException(503, "the database is not configured") from error


def loader(db: Annotated[Engine, Depends(engine)]) -> Loader:
    """Reads a run's results from Postgres; tests replace it."""
    return lambda run_id: DbResultStore(db, run_id).load()


@router.get("/runs/{run_id}/results")
def run_results(run_id: str, load: Annotated[Loader, Depends(loader)]) -> Response:
    """The run's results (`notinspec.results`, schema "notinspec-run-results"): levels, models,
    items and results, with the per level × model × mode summaries derived on read."""
    if not _RUN_ID.fullmatch(run_id):
        raise HTTPException(422, "bad run id")
    try:
        found = load(run_id)
    except LookupError as error:
        raise HTTPException(404, "run not found") from error
    except ValueError as error:
        # The run exists but no executor began it (no modes, models or levels yet):
        # `RunResults` refuses an empty run, and for the web it simply has no results yet.
        raise HTTPException(404, "the run has no results yet") from error
    except SQLAlchemyError as error:
        raise HTTPException(503, "the database is temporarily unavailable") from error
    return Response(results.dumps(found), media_type="application/json")
