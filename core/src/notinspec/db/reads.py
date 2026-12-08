"""What the web reads about runs (SPEC §9): the run list and a run's run.json, from Postgres.

Each function opens its own read-only session. The API only calls these.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, TypedDict

from sqlalchemy import Engine, case, cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from notinspec.cost import RunCost
from notinspec.db import cost, models
from notinspec.scoring_groups import REMOVED_WARNING
from notinspec.scoring_groups import verdict as score_verdict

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


class FindingView(TypedDict):
    """One finding of a run: the shape of `notinspec.findings.Finding`.

    Each evidence also has the `breadcrumb` and `source` (docs page) of its section, because
    `section_id` is a hash; both None when the run's docs have no such section.
    """

    key: str
    check: str
    kind: str
    subject: str
    message: str
    confidence: str
    evidence: list[dict[str, Any]]
    nli: list[dict[str, Any]]
    versions: dict[str, Any]


class ModelScoreView(TypedDict):
    """One model's part of a run's docs score (`score_point`)."""

    model: str
    mode: str  # base | calibrated
    provider: str | None
    e: float | None  # None: the PR touched none of the model's items
    se: float | None
    z: float | None
    per_level: dict[str, float]  # the effect per level
    count_a: int  # stable touched items
    count_b: int  # new and replacing items


class RunScoreView(TypedDict):
    """A run's docs score with its breakdown (SPEC §7.1), for the PR comment and the report.

    `state`: `scored` (a score), `no-touched-item` (a baseline, but no model has a z),
    `no-baseline` (a PR run done without a main run of its base commit: "no score: no
    baseline"), `failed` (the score step failed), `skipped` (evaluation off or no model ran),
    `pending` (not scored yet) or `not-a-pr` (main and CLI runs have no score). The numbers are
    None / empty unless a score row exists; `removed_warning` compares `removed` with the
    baseline's stored item count. `warning`: the score fails but the run passed,
    because every score only warns
    for now (`scoring_groups.WARN_ONLY`).
    """

    state: str
    score: int | None
    z: float | None
    threshold: int | None
    capped_by: str | None
    hard: bool | None  # at least 2 models have a z
    fails: bool | None
    warning: bool
    removed: int | None  # baseline items gone with their docs, listed, never scored
    baseline_items: int | None  # items of the baseline
    removed_warning: bool  # removed > 20 % of the baseline's items (SCORING_PLAN §3.2)
    scoring_version: int | None
    models: list[ModelScoreView]


_CONFIDENCE_ORDER = {"high": 0, "medium": 1, "low": 2}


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


def run_cost(engine: Engine, public_id: str) -> RunCost | None:
    """What the run cost (`notinspec.db.cost`); None for an unknown run."""
    with Session(engine) as session:
        run_id = session.scalar(select(models.Run.id).where(models.Run.public_id == public_id))
        return None if run_id is None else cost.run_cost(session, run_id)


def run_document(engine: Engine, public_id: str) -> bytes | None:
    """The run's run.json as the pipeline wrote it; None for an unknown run or one without it."""
    r, a = models.Run, models.RunArtifact
    with Session(engine) as session:
        return session.scalar(
            select(a.content)
            .join(r, r.id == a.run_id)
            .where(r.public_id == public_id, a.name == RUN_DOCUMENT)
        )


def findings(
    engine: Engine, public_id: str, *, include_low: bool = False
) -> list[FindingView] | None:
    """The run's findings, most trusted first, then by check and subject; None for an unknown run.

    `low` findings are not reported to the docs author until our team reviewed them (SPEC §6.5),
    and nothing records a review yet, so they are left out. `include_low` is for that review,
    never for a public page. A run whose checks found nothing (or did not run) has an empty list.
    """
    r, f = models.Run, models.Finding
    with Session(engine) as session:
        run = session.execute(
            select(r.id, r.ingestion_id).where(r.public_id == public_id)
        ).one_or_none()
        if run is None:
            return None
        query = select(f).where(f.run_id == run.id).order_by(f.id)
        if not include_low:
            query = query.where(f.confidence != "low")
        found = session.scalars(query).all()
        place = _places(session, run.ingestion_id, [e for row in found for e in row.evidence])
        views = [
            FindingView(
                key=row.key,
                check=row.check_code,
                kind=row.kind,
                subject=row.subject,
                message=row.message,
                confidence=row.confidence,
                evidence=[{**e, **place(e)} for e in row.evidence],
                nli=list(row.nli),
                versions=dict(row.versions),
            )
            for row in found
        ]
    return sorted(
        views,
        key=lambda v: (_CONFIDENCE_ORDER.get(v["confidence"], 3), v["check"], v["subject"]),
    )


def _places(
    session: Session, ingestion_id: int | None, evidence: list[dict[str, Any]]
) -> Callable[[dict[str, Any]], dict[str, str | None]]:
    """Evidence → the breadcrumb and docs page of its chunk, else of its section's first chunk."""
    c = models.Chunk
    keys = {e["chunk_id"] for e in evidence if e.get("chunk_id")}
    sections = {e["section_id"] for e in evidence if e.get("section_id")}
    by_chunk: dict[str, dict[str, str | None]] = {}
    by_section: dict[str, dict[str, str | None]] = {}
    if ingestion_id is not None and (keys or sections):
        rows = session.execute(
            select(c.chunk_key, c.section_id, c.breadcrumb, c.source)
            .where(
                c.ingestion_id == ingestion_id,
                or_(c.chunk_key.in_(keys), c.section_id.in_(sections)),
            )
            .order_by(c.part)
        )
        for key, section, breadcrumb, source in rows:
            where: dict[str, str | None] = {"breadcrumb": breadcrumb, "source": source}
            by_chunk[key] = where
            by_section.setdefault(section, where)
    unknown: dict[str, str | None] = {"breadcrumb": None, "source": None}

    def place(e: dict[str, Any]) -> dict[str, str | None]:
        return by_chunk.get(e.get("chunk_id") or "") or by_section.get(
            e.get("section_id") or "", unknown
        )

    return place


def run_score(engine: Engine, public_id: str) -> RunScoreView | None:
    """The run's stored docs score and its models; None for an unknown run."""
    r = models.Run
    with Session(engine) as session:
        run = session.scalar(select(r).where(r.public_id == public_id))
        if run is None:
            return None
        row = session.scalar(select(models.RunScore).where(models.RunScore.run_id == run.id))
        if row is None:
            return _no_score(_unscored_state(session, run))
        p = models.ScorePoint
        points = session.scalars(
            select(p)
            .where(p.run_id == run.id, p.scoring_version == row.scoring_version)
            .order_by(p.model)
        ).all()
        providers = {m["model"]: m.get("provider") for m in row.models}
        removed = points[0].count_removed if points else 0
        return {
            "state": "scored" if row.score is not None else "no-touched-item",
            "score": row.score,
            "z": row.z,
            "threshold": row.threshold,
            "capped_by": row.capped_by,
            "hard": row.hard,
            "fails": row.fails,
            # from `fails`, not `run.verdict`: the comment is written before the verdict is stored
            "warning": row.fails and score_verdict(row.fails) == "pass",
            "removed": removed,
            "baseline_items": row.baseline_items,
            "removed_warning": row.baseline_items is not None
            and removed > REMOVED_WARNING * row.baseline_items,
            "scoring_version": row.scoring_version,
            "models": [
                {
                    "model": point.model,
                    "mode": point.mode,
                    "provider": providers.get(point.model),
                    "e": point.e,
                    "se": point.se,
                    "z": point.z,
                    "per_level": dict(point.per_level),
                    "count_a": point.count_a,
                    "count_b": point.count_b,
                }
                for point in points
            ],
        }


def _unscored_state(session: Session, run: models.Run) -> str:
    if run.trigger != "pull_request":
        return "not-a-pr"
    status = session.scalar(
        select(models.RunStep.status).where(
            models.RunStep.run_id == run.id, models.RunStep.step == "score"
        )
    )
    if status == "done":  # done without a row: the step found no baseline
        return "no-baseline"
    return status if status in ("failed", "skipped") else "pending"


def _no_score(state: str) -> RunScoreView:
    return {
        "state": state,
        "score": None,
        "z": None,
        "threshold": None,
        "capped_by": None,
        "hard": None,
        "fails": None,
        "warning": False,
        "removed": None,
        "baseline_items": None,
        "removed_warning": False,
        "scoring_version": None,
        "models": [],
    }
