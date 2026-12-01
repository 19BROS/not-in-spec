"""The API's one database engine (one connection pool), shared by uploads and the read API."""

from functools import lru_cache

from fastapi import HTTPException
from sqlalchemy import Engine

from notinspec.db import DatabaseUrlError, database_url, make_engine


@lru_cache
def shared_engine() -> Engine:
    """The engine on DATABASE_URL, created once per process; DatabaseUrlError while unset."""
    return make_engine(database_url())


def engine() -> Engine:
    """FastAPI dependency: the shared engine, or 503 while DATABASE_URL is not set."""
    try:
        return shared_engine()
    except DatabaseUrlError as error:
        raise HTTPException(503, "the database is not configured") from error
