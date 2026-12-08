"""Writing pipeline output into the database, inside the caller's session (one transaction).

The functions take the JSON shape of the pipeline's dataclasses (see `notinspec.db.rows`), so
the worker, the API and the import of old run folders share them.

`project` and `ingestion` look a row up, then insert it. Two transactions doing that for the
same project or snapshot at once: the second gets an `IntegrityError` from the unique
constraint and must retry. Fine while the worker runs one job at a time; with parallel jobs,
switch them to `INSERT … ON CONFLICT DO NOTHING`.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from notinspec.db import models, rows

type Doc = Mapping[str, Any]


def project(session: Session, slug: str, *, name: str | None = None) -> models.Project:
    """The project with this slug; created (without a repository) when it does not exist."""
    found = session.scalar(select(models.Project).where(models.Project.slug == slug))
    if found is not None:
        return found
    created = models.Project(slug=slug, name=name or slug)
    session.add(created)
    session.flush()
    return created


_REPO_PART = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_SLUG = re.compile(r"[A-Za-z0-9_.-]{1,100}")


@dataclass(frozen=True)
class Registration:
    """What SPEC §11 registers for a project that uploads from the Action."""

    slug: str
    repository: str  # "owner/name", for display
    repository_id: int  # GitHub's numeric ID: the OIDC check compares this, not the name
    default_branch: str
    workflow: str  # file name below .github/workflows/, e.g. "notinspec.yml"
    name: str | None = None
    allowed_models: tuple[str, ...] = ()
    budget_per_run_usd: Decimal | None = None
    budget_per_month_usd: Decimal | None = None
    max_upload_bytes: int | None = None
    # the docs score's switch (SCORING_PLAN §5.3); None: a new project gets `off`, an update
    # keeps the value it has
    calibration: str | None = None

    def __post_init__(self) -> None:
        if not _SLUG.fullmatch(self.slug):
            raise ValueError(f"project must match {_SLUG.pattern}: {self.slug!r}")
        parts = self.repository.split("/")
        if len(parts) != 2 or not all(_REPO_PART.fullmatch(p) for p in parts):
            raise ValueError(f"repository must be owner/name: {self.repository!r}")
        if self.repository_id <= 0:
            raise ValueError("repository ID must be GitHub's positive numeric ID")
        if not self.default_branch.strip() or self.default_branch.startswith("refs/"):
            raise ValueError("default branch is a branch name like main, not a ref")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.ya?ml", self.workflow):
            raise ValueError(f"workflow must be a file name like notinspec.yml: {self.workflow!r}")
        for value in (self.budget_per_run_usd, self.budget_per_month_usd):
            if value is not None and value < 0:
                raise ValueError("a budget cannot be negative")
        if self.max_upload_bytes is not None and self.max_upload_bytes <= 0:
            raise ValueError("the upload limit must be positive")
        if self.calibration not in (None, *models.CALIBRATION):
            raise ValueError(f"calibration must be on or off: {self.calibration!r}")

    @property
    def workflow_path(self) -> str:
        """The path part of the OIDC `workflow_ref` (SPEC §11): owner/repo/.github/workflows/x."""
        return f"{self.repository}/.github/workflows/{self.workflow}"


def register_project(session: Session, reg: Registration) -> tuple[models.Project, bool]:
    """Register a project for uploads, or update the registration; True when it is new.

    A project a demo import created has no repository yet; registering it keeps its runs.
    """
    taken = session.scalar(
        select(models.Project).where(
            models.Project.repository_id == reg.repository_id, models.Project.slug != reg.slug
        )
    )
    if taken is not None:
        raise ValueError(f"repository ID {reg.repository_id} is registered as {taken.slug}")
    found = session.scalar(select(models.Project).where(models.Project.slug == reg.slug))
    proj = found or models.Project(slug=reg.slug, name=reg.name or reg.slug)
    if reg.name is not None:
        proj.name = reg.name
    proj.repository = reg.repository
    proj.repository_id = reg.repository_id
    proj.default_branch = reg.default_branch
    proj.workflow_path = reg.workflow_path
    proj.allowed_models = list(reg.allowed_models)
    proj.budget_per_run_usd = reg.budget_per_run_usd
    proj.budget_per_month_usd = reg.budget_per_month_usd
    proj.max_upload_bytes = reg.max_upload_bytes
    if reg.calibration is not None:
        proj.calibration = reg.calibration
    session.add(proj)
    session.flush()
    return proj, found is None


def ingestion(session: Session, proj: models.Project, doc: Doc) -> models.Ingestion:
    """ingestion.json → snapshot, files, chunks, inventory. Stored once per inputs + versions.

    The same inputs, config and versions always give the same chunks and inventory, so a second
    run on them reuses the rows.
    """
    snapshot = session.scalar(
        select(models.InputSnapshot).where(
            models.InputSnapshot.project_id == proj.id,
            models.InputSnapshot.input_hash == doc["input_hash"],
        )
    )
    if snapshot is None:
        snapshot = models.InputSnapshot(project_id=proj.id, input_hash=doc["input_hash"])
        session.add(snapshot)
        session.flush()
        session.add_all(rows.source_file(f, snapshot.id) for f in doc["files"])

    versions = rows.ingestion_versions(doc)
    key = rows.versions_hash(versions)
    found = session.scalar(
        select(models.Ingestion).where(
            models.Ingestion.snapshot_id == snapshot.id,
            models.Ingestion.config_hash == doc["config_hash"],
            models.Ingestion.versions_hash == key,
        )
    )
    if found is not None:
        return found
    ing = models.Ingestion(
        snapshot_id=snapshot.id,
        config_hash=doc["config_hash"],
        versions=versions,
        versions_hash=key,
        warnings=list(doc.get("warnings", [])),
        conflicts=list(doc.get("conflicts", [])),
        openapi=list(doc.get("openapi", [])),
    )
    session.add(ing)
    session.flush()
    session.add_all(rows.chunk(c, ing.id) for c in doc["chunks"])
    _inventory(session, ing.id, doc["inventory"])
    session.flush()
    return ing


def _inventory(session: Session, ingestion_id: int, inventory: Doc) -> None:
    symbols = [(s, rows.symbol(s, ingestion_id)) for s in inventory["symbols"]]
    session.add_all(row for _, row in symbols)
    session.flush()
    signatures = [
        (sig, rows.signature(sig, row.id, i))
        for s, row in symbols
        for i, sig in enumerate(s.get("signatures", []))
    ]
    session.add_all(row for _, row in signatures)
    session.flush()
    session.add_all(
        rows.parameter(p, row.id, i)
        for sig, row in signatures
        for i, p in enumerate(sig.get("parameters", []))
    )
    session.add_all(rows.change(c, ingestion_id, i) for i, c in enumerate(inventory["changes"]))


def chunk_ids(session: Session, ingestion_id: int) -> dict[str, int]:
    """`Chunk.id` (the pipeline's key) → row id, for the rows that point at chunks."""
    found = session.execute(
        select(models.Chunk.chunk_key, models.Chunk.id).where(
            models.Chunk.ingestion_id == ingestion_id
        )
    )
    return {key: row_id for key, row_id in found}


def claims(session: Session, run: models.Run, doc: Doc) -> int:
    """claims.json (grounded claims, dropped ones included) → claim and extraction_issue rows.

    Returns the number of claims stored.
    """
    if run.ingestion_id is None:
        raise ValueError(f"run {run.public_id} has no ingestion: claims need its chunks")
    ids = chunk_ids(session, run.ingestion_id)
    unknown = sorted({g["claim"]["chunk_id"] for g in doc["claims"]} - ids.keys())
    if unknown:
        raise ValueError(f"claims of chunks not in the run's ingestion: {', '.join(unknown)}")
    versions = doc["versions"]
    session.add_all(
        rows.claim(g, run.id, ids[g["claim"]["chunk_id"]], versions) for g in doc["claims"]
    )
    session.add_all(rows.extraction_failure(f, run.id) for f in doc.get("failures", []))
    session.add_all(rows.extraction_problem(p, run.id) for p in doc.get("problems", []))
    session.flush()
    return len(doc["claims"])


def findings(session: Session, run: models.Run, found: Iterable[Doc]) -> int:
    """A run's cross-check findings (`findings.Finding` as `rows.plain` writes it) → finding rows.

    Append-only, like the run's other output, and one row per key (a key includes its check). A
    key the run already has is skipped, so a retried step may store its findings again. The same
    key twice in `found` with different content is a bug in a check: ValueError. Returns the
    number of rows stored.
    """
    by_key: dict[str, Doc] = {}
    for f in found:
        if by_key.setdefault(f["key"], f) != f:
            raise ValueError(f"two different {f['check']} findings have the key {f['key']}")
    stored = set(session.scalars(select(models.Finding.key).where(models.Finding.run_id == run.id)))
    new = [f for key, f in by_key.items() if key not in stored]
    session.add_all(rows.finding(f, run.id) for f in new)
    session.flush()
    return len(new)


def llm_calls(session: Session, run: models.Run | None, calls: Iterable[Doc]) -> int:
    count = 0
    for call in calls:
        session.add(rows.llm_call(call, run.id if run is not None else None))
        count += 1
    session.flush()
    return count


def claim_answers(session: Session, entries: Iterable[tuple[Doc, Doc]]) -> int:
    """Claim store entries; an entry already stored (same key, same answer) is skipped.

    Run folders often carry a copy of the same store (`notinspec demo --claims-store`).
    """
    count = 0
    for key, answer in entries:
        row = rows.claim_answer(key, answer)
        if _stored(session, row):
            continue
        session.add(row)
        session.flush()
        count += 1
    return count


def _stored(session: Session, row: models.ClaimAnswer) -> bool:
    a = models.ClaimAnswer
    found = session.scalar(
        select(a.id)
        .where(
            a.content_hash == row.content_hash,
            a.breadcrumb == row.breadcrumb,
            a.extractor == row.extractor,
            a.model == row.model,
            a.prompt_version == row.prompt_version,
            a.reasoning_effort.is_not_distinct_from(row.reasoning_effort),
            a.parser_version.is_not_distinct_from(row.parser_version),
            a.thinking.is_not_distinct_from(row.thinking),
            a.prompt_hash == row.prompt_hash,
            a.run_ref == row.run_ref,
        )
        .limit(1)
    )
    return found is not None
