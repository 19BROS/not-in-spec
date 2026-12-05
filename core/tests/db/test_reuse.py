"""Reuse across runs (SCRUM-105): NLI scores and answers of the models under test."""

from dataclasses import asdict

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from notinspec.claims.store import LlmCall
from notinspec.db import models
from notinspec.db.stores import DbCallLog, DbNliStore, DbResponseCache
from notinspec.nli import ARGMAX, MemoryNliStore, NliKey, NliScores, cached_nli
from notinspec.runner import CacheKey, ChatRequest, Message
from notinspec.runner.executor import CALL_ROLE

KEY = NliKey("fake/nli", "v1", "argmax", "The pool keeps idle connections.", "Idle are kept.")
REQUEST = ChatRequest("qwen/qwen3.8-27b", (Message("user", "Is it?"),), max_tokens=512)


def _run(engine: Engine, public_id: str) -> int:
    with Session(engine) as session, session.begin():
        project = session.scalar(select(models.Project).where(models.Project.slug == "lib"))
        if project is None:
            project = models.Project(slug="lib", name="lib")
            session.add(project)
            session.flush()
        run = models.Run(
            public_id=public_id,
            project_id=project.id,
            trigger="cli",
            status="running",
            tool_version="0",
        )
        session.add(run)
        session.flush()
        return run.id


def test_nli_scores_are_stored_and_the_latest_wins(engine: Engine) -> None:
    run = _run(engine, "run-1")
    store = DbNliStore(engine)
    other = NliKey("fake/nli", "v2", "argmax", KEY.premise, KEY.hypothesis)
    store.put_many([(KEY, NliScores(0.1, 0.8, 0.1)), (other, NliScores(0.2, 0.2, 0.6))], "run-1")
    store.put_many([(KEY, NliScores(0.9, 0.05, 0.05, True, "typesafe/jev-1"))], "run-1")
    assert store.get_many([KEY, other, NliKey("m", "v", "r", "p", "h")]) == {
        KEY.hash: NliScores(0.9, 0.05, 0.05, True, "typesafe/jev-1"),
        other.hash: NliScores(0.2, 0.2, 0.6),
    }
    with Session(engine) as session:
        row = session.scalars(select(models.NliScore).order_by(models.NliScore.id)).first()
        assert row is not None
        assert (row.run_id, row.run_ref, row.premise, row.score_version) == (
            run, "run-1", KEY.premise, "v1",
        )  # fmt: skip
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text("UPDATE nli_score SET entailment = 0"))


def test_a_cli_run_stores_without_a_run_row(engine: Engine) -> None:
    with pytest.raises(LookupError, match="not in the database"):
        DbNliStore(engine).put_many([(KEY, NliScores(1.0, 0.0, 0.0))], "cli-run")
    DbNliStore(engine, require_run=False).put_many([(KEY, NliScores(1.0, 0.0, 0.0))], "cli-run")
    assert DbNliStore(engine).get_many([KEY]) == {KEY.hash: NliScores(1.0, 0.0, 0.0)}


def test_a_second_run_scores_only_new_pairs_through_the_database(engine: Engine) -> None:
    _run(engine, "run-1")
    _run(engine, "run-2")
    asked: list[tuple[str, str]] = []

    class Fake:
        model_id = "fake/nli"
        revision = "r"
        score_version = "v1"
        decision_rule = ARGMAX

        def score(self, pairs):  # type: ignore[no-untyped-def]
            asked.extend(pairs)
            return [NliScores(0.7, 0.2, 0.1) for _ in pairs]

    pair = (KEY.premise, KEY.hypothesis)
    cached_nli(Fake(), DbNliStore(engine), "run-1").score([pair])
    second = cached_nli(Fake(), DbNliStore(engine), "run-2")
    assert second.score([pair]) == [NliScores(0.7, 0.2, 0.1)]
    assert asked == [pair]
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(models.NliScore)) == 1
    assert MemoryNliStore().get_many([KEY]) == {}


def _call(run_id: str, *, error: str | None = None, role: str = CALL_ROLE, content: str = "Yes"):
    response = {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "model": REQUEST.model,
    }
    return LlmCall(
        run_id=run_id,
        role=role,
        extractor=role,
        chunk_id=None,
        model=REQUEST.model,
        prompt_hash=REQUEST.prompt_hash(),
        request=asdict(REQUEST),
        response=None if error else response,
        error=error,
        time="2026-12-05T10:00:00+00:00",
    )


def test_an_answer_of_an_earlier_run_is_reused(engine: Engine) -> None:
    for run in ("run-1", "run-2", "run-3"):
        _run(engine, run)
    log = DbCallLog(engine)
    cache = DbResponseCache(engine)
    key = CacheKey("run-2", REQUEST.model, REQUEST.prompt_hash())
    assert cache.get(key) is None
    log.append(_call("run-1", error="HTTP 503"))  # a failed call is never reused
    log.append(_call("run-1", role="decision"))  # neither is another role's
    assert cache.get(key) is None
    log.append(_call("run-1", content="Yes"))
    reused = cache.get(key)
    assert reused is not None and reused.reused and reused.content == "Yes"
    log.append(_call("run-2", content="No"))  # the run's own answer wins (a resumed run)
    own = cache.get(key)
    assert own is not None and not own.reused and own.content == "No"
    other = cache.get(CacheKey("run-3", REQUEST.model, REQUEST.prompt_hash()))
    assert other is not None and other.reused and other.content == "No"  # the latest
    assert cache.get(CacheKey("run-3", "other/model", REQUEST.prompt_hash())) is None
