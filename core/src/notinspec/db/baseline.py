"""The baseline of a PR run and the sections changed since it (SPEC §7, SCRUM-105).

The baseline is the latest main run (`push` or `workflow_dispatch`) of the same project whose
commit is the PR's base commit (`upload.base_sha`, the merge commit's first parent; for lookup
only, never proof, SPEC §11) and that read its inputs. A run that finished `done` wins over one
that ended with an error after reading them. The nearest other main run is not looked for yet,
and no verdict is computed from it (SCRUM-89).
"""

from sqlalchemy import case, select
from sqlalchemy.orm import Session

from notinspec.db import models
from notinspec.section_diff import Baseline, ChunkState, changed_sections

MAIN_TRIGGERS = ("push", "workflow_dispatch")


def find_baseline(session: Session, run: models.Run, base_sha: str | None) -> models.Run | None:
    if base_sha is None:
        return None
    r = models.Run
    return session.scalar(
        select(r)
        .where(
            r.project_id == run.project_id,
            r.id != run.id,
            r.commit_sha == base_sha,
            r.trigger.in_(MAIN_TRIGGERS),
            r.status.in_(("done", "error")),
            r.ingestion_id.is_not(None),
        )
        .order_by(case((r.status == "done", 0), else_=1), r.id.desc())
        .limit(1)
    )


def chunk_states(session: Session, ingestion_id: int) -> list[ChunkState]:
    """The chunks of an ingestion in docs order (the order they were stored in)."""
    c = models.Chunk
    found = session.execute(
        select(c.chunk_key, c.section_id, c.content_hash, c.breadcrumb)
        .where(c.ingestion_id == ingestion_id)
        .order_by(c.id)
    )
    return [ChunkState(*row) for row in found]


def pr_baseline(session: Session, run: models.Run, base_sha: str | None) -> Baseline | None:
    """The run's baseline and its changed sections; sets `run.baseline_run_id`. None: no
    baseline, or the run has no ingestion yet."""
    found = find_baseline(session, run, base_sha)
    run.baseline_run_id = found.id if found is not None else None
    if found is None or found.ingestion_id is None or run.ingestion_id is None:
        return None
    after = chunk_states(session, run.ingestion_id)
    changes = changed_sections(chunk_states(session, found.ingestion_id), after)
    sections = len({c.section_id for c in after})
    return Baseline(found.public_id, found.commit_sha or "", sections, changes)


def baseline_chunks(session: Session, public_id: str) -> list[ChunkState] | None:
    """The chunks of a PR run's baseline, before the run's own ingestion is stored (its claims
    step). None: not a PR run, or no baseline yet."""
    run = session.scalar(select(models.Run).where(models.Run.public_id == public_id))
    if run is None or run.trigger != "pull_request":
        return None
    base_sha = session.scalar(select(models.Upload.base_sha).where(models.Upload.run_id == run.id))
    found = find_baseline(session, run, base_sha)
    if found is None or found.ingestion_id is None:
        return None
    return chunk_states(session, found.ingestion_id)
