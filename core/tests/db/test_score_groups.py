"""`run_score_groups`: a PR run's item groups read from Postgres (TEST_DATABASE_URL)."""

from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from notinspec.db import models
from notinspec.db.score_groups import run_score_groups
from notinspec.scoring import ItemOutcome, ReferenceItem
from notinspec.scoring_groups import ModelGroups, ScoreGroups

MODEL = "test/model"


def _chunk(ingestion_id: int, key: str, section: str, content: str) -> models.Chunk:
    return models.Chunk(
        ingestion_id=ingestion_id, chunk_key=key, section_id=section, content_hash=content,
        source="guide", heading_path=["lib", section], breadcrumb=f"lib > {section}",
        heading_level=2, occurrence=0, part=1, parts=1, start_line=1, end_line=2, tokens=10,
        oversized=False, text=content, blocks=[],
    )  # fmt: skip


def _ingestion(session: Session, project: models.Project, input_hash: str) -> int:
    snapshot = models.InputSnapshot(project_id=project.id, input_hash=input_hash)
    session.add(snapshot)
    session.flush()
    ingestion = models.Ingestion(
        snapshot_id=snapshot.id, config_hash="c", versions={}, versions_hash="v"
    )
    session.add(ingestion)
    session.flush()
    return ingestion.id


def _item(
    session: Session, project: models.Project, key: str, level: str, chunk: str, **extra: Any
) -> int:
    row = models.TestItem(
        project_id=project.id, identity_key=key, level=level, operator=extra.get("operator"),
        operator_version=1, format="python", difficulty="explicit-single-step",
        question_kind=extra.get("kind"), chunk_key=chunk, chunk_keys=[chunk],
        reference={}, wording={"text": key}, generator_version=1,
        input_snapshot_id=extra["snapshot"],
    )  # fmt: skip
    session.add(row)
    session.flush()
    return row.id


def _run(session: Session, project: models.Project, public_id: str, **values: Any) -> models.Run:
    run = models.Run(
        public_id=public_id, project_id=project.id, status="done", tool_version="0", **values
    )
    session.add(run)
    session.flush()
    return run


def _results(session: Session, run: models.Run, item: int, scores: list[float | None],
             prompt: str, mode: str = "gold") -> None:  # fmt: skip
    if mode == "gold":  # every item here has gold rows; the item is asked once
        session.add(models.RunTestItem(run_id=run.id, test_item_id=item, role="candidate"))
    for slot, score in enumerate(scores):
        answered = score is not None
        session.add(
            models.Result(
                run_id=run.id,
                test_item_id=item,
                model=MODEL,
                mode=mode,
                paraphrase=slot,
                repeat=0,
                prompt_hash=f"{prompt}-{slot}" if answered else None,
                status="evaluated" if answered else "no-answer",
                score=score,
                passed=score == 1.0 if answered else None,
                error_category=("success" if score == 1.0 else "wrong-answer")
                if answered
                else None,
            )  # fmt: skip
        )
    session.flush()


def test_a_pr_runs_items_are_grouped_against_its_baseline(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        project = models.Project(slug="lib", name="lib")
        session.add(project)
        session.flush()
        before = _ingestion(session, project, "ih-main")
        after = _ingestion(session, project, "ih-pr")
        session.add_all(
            [
                _chunk(before, "c-a", "A", "a"),
                _chunk(before, "c-b", "B", "b"),
                _chunk(before, "c-d", "D", "d"),
                _chunk(after, "c-a", "A", "a"),
                _chunk(after, "c-b", "B", "b, edited"),
                _chunk(after, "c-e", "E", "e"),  # D removed, E added
            ]
        )
        snapshot = session.get_one(models.Ingestion, before).snapshot_id
        ids = {
            key: _item(session, project, key, level, chunk, snapshot=snapshot, **extra)
            for key, level, chunk, extra in [
                ("same", "L0", "c-a", {"kind": "exists"}),
                ("edited", "L3", "c-b", {"operator": "copy", "kind": "calls"}),
                ("added", "L1", "c-e", {"kind": "path"}),
                ("deleted", "L0", "c-d", {"kind": "choice"}),
                ("capped-out", "L0", "c-a", {"kind": "exists"}),
                ("capped-in", "L1", "c-a", {"kind": "default"}),
            ]
        }
        main = _run(session, project, "main", trigger="push", ingestion_id=before)
        pr = _run(
            session, project, "pr", trigger="pull_request", ingestion_id=after,
            baseline_run_id=main.id,
        )  # fmt: skip
        alone = _run(session, project, "no-base", trigger="pull_request", ingestion_id=after)
        _results(session, main, ids["same"], [1.0], "same")
        _results(session, main, ids["edited"], [1.0, 1.0], "edited")
        _results(session, main, ids["deleted"], [0.0], "deleted")
        _results(session, main, ids["capped-out"], [1.0], "capped-out")
        _results(session, pr, ids["same"], [1.0], "same")
        _results(session, pr, ids["same"], [0.0], "no-docs", mode="none")  # not scored
        _results(session, pr, ids["edited"], [0.0, 1.0, None], "edited-pr")  # k = 3, 1 failed
        _results(session, pr, ids["added"], [0.5], "added")
        _results(session, pr, ids["capped-in"], [1.0], "capped-in")
        pr_id, alone_id = pr.id, alone.id

    with Session(engine) as session:
        assert run_score_groups(session, session.get_one(models.Run, alone_id)) is None
        groups = run_score_groups(session, session.get_one(models.Run, pr_id))
    assert groups == ScoreGroups(
        models=(
            ModelGroups(
                MODEL,
                outcomes=(
                    ItemOutcome("added", "L1", "path", "B", 0.5, 1, 0.0),
                    ItemOutcome("edited", "L3", "copy", "A", 1.0, 2, 0.0, 2.0, 2),
                ),
                references=(
                    ReferenceItem("L0", "exists", 1.0, 1, 0.5),  # capped-out
                    ReferenceItem("L0", "choice", 0.0, 1, 0.25),  # deleted
                    ReferenceItem("L3", "copy", 2.0, 2, 0.0),  # edited
                    ReferenceItem("L0", "exists", 1.0, 1, 0.5),  # same
                ),
                untouched=1,
                unpaired=1,  # capped-in: section A did not change
                unanswered=0,
                request_changed=0,
            ),
        ),
        baseline_items=4,
        removed=1,  # deleted: section D is gone
        dropped=1,  # capped-out: section A did not change
    )
