"""The item groups of a run against an earlier run, read from the database (SCRUM-112).

A PR run against its baseline (`run_score_groups`), and a main run against the project's
previous main run (`score_groups_between`, a calibration step, SCORING_PLAN §5.2): the same
groups either way. Reads what both runs asked (`run_test_item`, and any item with a `result`
row) and their scored result rows, maps each item's gold-context chunks to sections through
the two ingestions, and calls `notinspec.scoring_groups.score_groups`. The grouping rules
are documented there.
"""

from collections.abc import Collection
from typing import cast

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from notinspec.db import models
from notinspec.db.baseline import chunk_states
from notinspec.scoring import Level, ReferenceItem
from notinspec.scoring_groups import (
    SCORED_MODES,
    Answer,
    GroupItem,
    RunAnswers,
    ScoreGroups,
    chance,
    reference_items,
    score_groups,
)
from notinspec.section_diff import changed_sections


def run_score_groups(session: Session, run: models.Run) -> ScoreGroups | None:
    """The groups of `run` against `run.baseline_run_id`; None without a baseline."""
    if run.baseline_run_id is None:
        return None
    return score_groups_between(session, session.get_one(models.Run, run.baseline_run_id), run)


def score_groups_between(session: Session, baseline: models.Run, run: models.Run) -> ScoreGroups:
    """The groups of `run` against an earlier run `baseline`: a PR's baseline, or the previous
    main run of a main run."""
    ingestions = [i for i in (baseline.ingestion_id, run.ingestion_id) if i is not None]
    changed: set[str] | None = None
    if baseline.ingestion_id is not None and run.ingestion_id is not None:
        changed = {
            c.section_id
            for c in changed_sections(
                chunk_states(session, baseline.ingestion_id),
                chunk_states(session, run.ingestion_id),
            )
        }
    return score_groups(
        _run_answers(session, baseline.id, ingestions),
        _run_answers(session, run.id, ingestions),
        changed_sections=changed,
    )


def run_references(
    session: Session, run_ids: Collection[int]
) -> dict[int, dict[str, dict[str, ReferenceItem]]]:
    """Run → model → item ID → its counted gold item in the run: the runs of a calibration
    window, for `scoring.window_reference` (SCORING_PLAN §4.2)."""
    return {
        run_id: reference_items(_run_answers(session, run_id, ()))
        for run_id in sorted(set(run_ids))
    }


def _run_answers(session: Session, run_id: int, ingestions: Collection[int]) -> RunAnswers:
    t, r = models.TestItem, models.Result
    asked = select(models.RunTestItem.test_item_id).where(models.RunTestItem.run_id == run_id)
    answered = select(r.test_item_id).where(r.run_id == run_id)
    rows = session.scalars(
        select(t).where(or_(t.id.in_(asked), t.id.in_(answered))).order_by(t.identity_key)
    ).all()
    sections = _sections(session, ingestions, {k for row in rows for k in row.chunk_keys})
    items = [
        GroupItem(
            row.identity_key,
            cast(Level, row.level),
            row.operator or row.question_kind or row.level,
            chance(row.question_kind),
            _item_sections(row.chunk_keys or [row.chunk_key], sections),
        )
        for row in rows
    ]
    found = session.execute(
        select(
            t.identity_key,
            r.model,
            r.mode,
            r.paraphrase,
            r.repeat,
            r.prompt_hash,
            r.status,
            r.score,
            r.error_category,
        )
        .join(t, t.id == r.test_item_id)
        .where(r.run_id == run_id, r.mode.in_(SCORED_MODES))
    )
    return RunAnswers(items, [Answer(*row) for row in found])


def _sections(session: Session, ingestions: Collection[int], keys: set[str]) -> dict[str, str]:
    """Chunk key → section ID, from either ingestion (a chunk ID survives text edits)."""
    if not ingestions or not keys:
        return {}
    c = models.Chunk
    found = session.execute(
        select(c.chunk_key, c.section_id).where(
            c.ingestion_id.in_(list(ingestions)), c.chunk_key.in_(list(keys))
        )
    )
    return {key: section for key, section in found}


def _item_sections(keys: list[str], sections: dict[str, str]) -> frozenset[str] | None:
    """None when a chunk is in neither ingestion: unknown, which counts as changed."""
    if any(key not in sections for key in keys):
        return None
    return frozenset(sections[key] for key in keys)
