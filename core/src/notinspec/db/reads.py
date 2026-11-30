"""What the web reads about runs (SPEC §9): the run list and a run's run.json, from Postgres.

Each function opens its own read-only session. The API only calls these.
"""

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, exists, select
from sqlalchemy.orm import Session

from notinspec.db import models

RUN_DOCUMENT = "run.json"  # the dashboard's document, stored as a run artifact
MAX_RUNS = 200


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _counts(document: bytes | None) -> Any:
    """`counts` of a stored run.json; None while the run has none (queued, failed input)."""
    if document is None:
        return None
    try:
        data = json.loads(document)
    except ValueError:
        return None
    return data.get("counts") if isinstance(data, dict) else None


def runs(engine: Engine, *, limit: int = MAX_RUNS) -> list[dict[str, Any]]:
    """The newest runs, newest first: what the run list shows, in the web's RunSummary shape.

    `counts` come from the run's run.json (None until it has one); `results` says whether the
    run has any result row, so the list can link to the results screen.
    """
    r, a = models.Run, models.RunArtifact
    has_results = exists().where(models.Result.run_id == r.id)
    query = (
        select(r, models.Project.slug, a.content, has_results)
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
                "results": bool(results),
                "counts": _counts(document),
            }
            for run, slug, document, results in session.execute(query)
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
