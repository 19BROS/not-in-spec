"""What the web reads about runs (SPEC §9): the run list and a run's run.json, from Postgres.

Each function opens its own read-only session. The API only calls these.
"""

from datetime import UTC, datetime
from typing import Any, TypedDict

from sqlalchemy import Engine, case, cast, exists, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from notinspec.db import models

RUN_DOCUMENT = "run.json"  # the dashboard's document, stored as a run artifact
MAX_RUNS = 200


class RunSummary(TypedDict):
    """One row of the run list; the web's `RunSummary` (web/src/types.ts) mirrors it."""

    id: str
    project: str
    created_at: str  # ISO 8601, UTC
    commit: str  # "" when the run has no commit (a CLI run)
    trigger: str
    status: str
    verdict: str | None
    error: str | None
    document: bool  # the run has a run.json, so the dashboard can open it
    results: bool  # the run has results, so the list can link to the results screen
    counts: dict[str, Any] | None  # `counts` of the run.json; None until it has one


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def runs(engine: Engine, *, limit: int = MAX_RUNS) -> list[RunSummary]:
    """The newest runs, newest first: what the run list shows.

    Postgres picks `counts` out of each run.json, so the list never loads whole documents
    (they are up to ~1 MB each).
    """
    r, a = models.Run, models.RunArtifact
    has_results = exists().where(models.Result.run_id == r.id)
    document = func.convert_from(a.content, "UTF8")
    # JSON allows \u0000 but Postgres jsonb does not (#136): such a run gets counts None
    # instead of failing the whole list. pg_input_is_valid needs Postgres 16+ (we run 17).
    counts = case(
        (func.pg_input_is_valid(document, "jsonb"), cast(document, JSONB)["counts"]),
        else_=None,
    )
    query = (
        select(r, models.Project.slug, counts, a.id.is_not(None), has_results)
        .join(models.Project, models.Project.id == r.project_id)
        .outerjoin(a, (a.run_id == r.id) & (a.name == RUN_DOCUMENT))
        .order_by(r.created_at.desc(), r.id.desc())
        .limit(limit)
    )
    with Session(engine) as session:
        return [
            {
                "id": run.public_id,
                "project": slug,
                "created_at": _utc(run.created_at),
                "commit": run.commit_sha or "",
                "trigger": run.trigger,
                "status": run.status,
                "verdict": run.verdict,
                "error": run.error,
                "document": bool(document),
                "results": bool(results),
                "counts": found if isinstance(found, dict) else None,
            }
            for run, slug, found, document, results in session.execute(query)
        ]


def run_document(engine: Engine, public_id: str) -> bytes | None:
    """The run's run.json as the pipeline wrote it; None for an unknown run or one without it."""
    r, a = models.Run, models.RunArtifact
    with Session(engine) as session:
        return session.scalar(
            select(a.content)
            .join(r, r.id == a.run_id)
            .where(r.public_id == public_id, a.name == RUN_DOCUMENT)
        )
