"""`DbResultStore`: run results in Postgres (TEST_DATABASE_URL); the first tests need no DB."""

from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from notinspec.adapters.canonical import content_hash
from notinspec.db import models
from notinspec.db.results import DbResultStore
from notinspec.inventory import Source
from notinspec.results import (
    AVAILABILITIES,
    CATEGORIES,
    LEVELS,
    MODEL_STATES,
    MODES,
    STATUSES,
    ItemInfo,
    LevelState,
    MemoryResultStore,
    ModelRun,
    Result,
    RunResults,
    item_info,
)
from notinspec.tasks.models import (
    ChoiceReference,
    ExistsReference,
    Option,
    RequiredParametersReference,
    Subject,
    TaskText,
)
from notinspec.tasks.models import TestItem as Item  # not a pytest class

RUN = "20261202T1000Z-urllib3-ab12"
QWEN, GPT_OSS = "qwen/qwen3.8-27b", "openai/gpt-oss-20b"
OPTIONS = (Option("connect", "connect"), Option("pool", "pool"), Option("read_s", "read_s"),
           Option("ms", "ms"))  # fmt: skip
CHUNKS = {
    "k-retry": ("reference/urllib3.util", "urllib3 > API Reference > Utilities > Retry"),
    "k-timeout": ("reference/urllib3.util", "urllib3 > API Reference > Utilities > Timeout"),
    "k-request": ("reference/urllib3", "urllib3 > API Reference > urllib3.request"),
}


def test_db_value_sets_match_the_contract() -> None:
    """The CHECKs of models.py list the same values as notinspec.results."""
    assert models.LEVELS == LEVELS
    assert models.MODES == MODES
    assert models.RESULT_STATUSES == STATUSES
    assert models.AVAILABILITIES == AVAILABILITIES
    assert models.MODEL_STATES == MODEL_STATES
    assert set(models.ERROR_CATEGORIES) == {c for cs in CATEGORIES.values() for c in cs}


def test_item_role_is_checked() -> None:
    with pytest.raises(ValueError, match="item_role"):
        DbResultStore(None, RUN, item_role="golden")  # type: ignore[arg-type]


def items() -> list[Item]:
    def item(chunk: str, level: str, reference: Any, text: str) -> Item:
        return Item(
            project="urllib3",
            chunk_id=chunk,
            chunk_ids=(chunk,),
            level=level,  # type: ignore[arg-type]
            question_kind=reference.kind,
            reference=reference,
            sources=(Source("signature", section_id=f"s-{chunk}"),),
            wording=TaskText(text, (f"{text} (1)", f"{text} (2)")),
            input_snapshot_hash="ih",
            docs_version="2.5.0",
        )

    return [
        item("k-retry", "L0", ExistsReference(Subject("urllib3.util.Retry", "backoff_max"), True),
             "Does Retry take backoff_max?"),
        item("k-timeout", "L0", ChoiceReference(Subject("urllib3.util.Timeout", "connect"),
             OPTIONS, "connect"), "Which is a parameter of Timeout?"),
        item("k-request", "L1", RequiredParametersReference(Subject("urllib3.request"),
             ("method", "url")), "Which parameters of urllib3.request are required?"),
    ]  # fmt: skip


def infos() -> list[ItemInfo]:
    return [
        item_info(i, breadcrumb=CHUNKS[i.chunk_id][1], source=CHUNKS[i.chunk_id][0])
        for i in items()
    ]


def result(item: ItemInfo, model: str, mode: str, category: str | None, **extra: Any) -> Result:
    answered = category is not None or extra.get("reason", "").startswith("no evaluator")
    values: dict[str, Any] = {
        "item_id": item.id,
        "level": item.level,
        "model": model,
        "mode": mode,
        "status": "evaluated" if category else "not-evaluated" if answered else "no-answer",
        "option_order": tuple(o.id for o in item.options) if item.options else None,
        "answer": "B" if answered else None,
        "call": content_hash([model, item.id, mode]) if answered else None,
    }
    if category:
        values |= {"score": 1.0 if category == "success" else 0.0, "category": category,
                   "evaluator": "l0-exists", "evaluator_version": 1}  # fmt: skip
    return Result(**values | extra)


def run_results(results: tuple[Result, ...] = ()) -> RunResults:
    return RunResults(
        run_id=RUN,
        project="urllib3",
        created_at="2026-12-02T10:00:00+00:00",
        tool_version="0.0.0",
        modes=("none", "gold"),
        models=(
            ModelRun(QWEN, "groq", {"temperature": 0.0, "max_tokens": 1024}),
            ModelRun(GPT_OSS, "groq", {"temperature": 0.0}, "stopped", "quota"),
        ),
        levels=(
            LevelState("L0", "available"),
            LevelState("L1", "available"),
            LevelState("L2", "not-implemented", "not built yet"),
            LevelState("L3", "no-items", "no examples"),
            LevelState("L4", "out-of-scope", "OpenAPI only"),
        ),
        items=tuple(infos()),
        results=results,
    )


def sample_results() -> tuple[Result, ...]:
    exists, choice, required = infos()
    return (
        result(exists, QWEN, "none", "success", tokens_in=40, tokens_out=2, cost_usd=0.0),
        result(exists, QWEN, "gold", "wrong-answer"),
        result(choice, QWEN, "none", "success", detail={"label": "B", "option": "connect"}),
        result(required, QWEN, "none", "wrong-answer", score=2 / 3,
               detail={"jaccard": 2 / 3, "answered": ["body", "method", "url"]}),
        result(required, QWEN, "gold", None, reason="no evaluator for L1 in this run"),
        result(exists, GPT_OSS, "none", None, reason="quota-exhausted: retry after 3600s"),
    )  # fmt: skip


def setup(engine: Engine) -> None:
    """Project, snapshot, ingestion with the items' chunks, the run, the stored test items."""
    with Session(engine) as session, session.begin():
        project = models.Project(slug="urllib3", name="urllib3")
        session.add(project)
        session.flush()
        snapshot = models.InputSnapshot(project_id=project.id, input_hash="ih")
        session.add(snapshot)
        session.flush()
        ingestion = models.Ingestion(
            snapshot_id=snapshot.id, config_hash="c", versions={}, versions_hash="v"
        )
        session.add(ingestion)
        session.flush()
        for key, (source, breadcrumb) in CHUNKS.items():
            session.add(
                models.Chunk(
                    ingestion_id=ingestion.id,
                    chunk_key=key,
                    section_id=f"s-{key}",
                    content_hash="h",
                    source=source,
                    heading_path=breadcrumb.split(" > "),
                    breadcrumb=breadcrumb,
                    heading_level=2,
                    occurrence=0,
                    part=1,
                    parts=1,
                    start_line=1,
                    end_line=2,
                    tokens=10,
                    oversized=False,
                    text="t",
                    blocks=[],
                )  # fmt: skip
            )
        session.add(
            models.Run(
                public_id=RUN,
                project_id=project.id,
                ingestion_id=ingestion.id,
                trigger="cli",
                status="running",
                tool_version="0.0.0",
                created_at=datetime(2026, 12, 2, 10, tzinfo=UTC),
            )
        )
        for item in items():  # as notinspec.db.golden.store_items (#67) stores them
            session.add(
                models.TestItem(
                    project_id=project.id,
                    identity_key=item.id,
                    level=item.level,
                    operator=item.operator,
                    operator_version=item.operator_version,
                    format=item.format,
                    difficulty=item.difficulty,
                    question_kind=item.question_kind,
                    chunk_key=item.chunk_id,
                    chunk_keys=list(item.chunk_ids),
                    symbol_path=item.reference.subject.symbol,
                    reference=asdict(item.reference),
                    wording=asdict(item.wording),
                    sources=[asdict(s) for s in item.sources],
                    generator_version=item.generator_version,
                    input_snapshot_id=snapshot.id,
                    docs_version=item.docs_version,
                )
            )


@pytest.fixture
def store(engine: Engine) -> DbResultStore:
    setup(engine)
    return DbResultStore(engine, RUN)


def test_round_trip_matches_the_memory_store(store: DbResultStore) -> None:
    run = run_results(sample_results())
    store.begin(run)
    memory = MemoryResultStore()
    memory.begin(run)
    assert store.load() == memory.load() == run
    assert store.load().cells == run.cells


def test_results_arrive_one_at_a_time_and_a_resumed_run_skips_stored_ones(
    store: DbResultStore,
) -> None:
    store.begin(run_results())
    assert store.load().results == ()
    first, *rest = sample_results()
    assert store.add([first]) == 1
    assert store.keys() == {first.key}
    store.begin(run_results())  # a resumed run begins again: nothing is duplicated
    assert store.add(sample_results()) == len(rest)  # the first one is skipped
    assert store.add(sample_results()) == 0
    assert store.load() == run_results(sample_results())


def test_a_stored_result_never_changes(store: DbResultStore) -> None:
    first = sample_results()[0]
    store.begin(run_results((first,)))
    assert store.add([replace(first, answer="No.", category="wrong-answer", score=0.0)]) == 0
    assert store.load().results == (first,)
    with pytest.raises(DBAPIError, match="append-only"), store.engine.begin() as conn:
        conn.execute(text("UPDATE result SET score = 0"))


def test_model_and_level_states_change(store: DbResultStore) -> None:
    store.begin(run_results(sample_results()))
    store.update_model(ModelRun(GPT_OSS, "groq", {"temperature": 0.0}))  # resumed: done now
    store.update_level(LevelState("L2", "failed", "L2 generation crashed"))
    loaded = store.load()
    assert {m.model: m.state for m in loaded.models} == {GPT_OSS: "done", QWEN: "done"}
    assert loaded.levels[2] == LevelState("L2", "failed", "L2 generation crashed")
    with pytest.raises(ValueError, match="not in run"):
        store.update_model(ModelRun("other/model", "groq", {}))


def test_result_links_its_raw_response(store: DbResultStore) -> None:
    first = sample_results()[0]
    with Session(store.engine) as session, session.begin():
        run_id = session.scalar(select(models.Run.id).where(models.Run.public_id == RUN))
        common: dict[str, Any] = {
            "run_id": run_id,
            "run_ref": RUN,
            "role": "model-under-test",
            "model": QWEN,
            "prompt_hash": first.call,
            "request": {},
            "created_at": datetime.now(UTC),
        }
        session.add(models.LlmCall(**common, response=None, error="timed-out"))
        session.add(models.LlmCall(**common, response={"choices": []}))
    store.begin(run_results((first,)))
    with Session(store.engine) as session:
        row = session.scalars(select(models.Result)).one()
        call = session.get_one(models.LlmCall, row.llm_call_id)
        assert call.response == {"choices": []}  # the answer, not the timed-out attempt
        assert row.model_params == {"temperature": 0.0, "max_tokens": 1024}


def test_items_without_their_chunk_still_load(store: DbResultStore) -> None:
    with store.engine.begin() as conn:
        conn.execute(text("UPDATE run SET ingestion_id = NULL"))
    store.begin(run_results())
    shown = {i.chunk_id: i for i in store.load().items}
    assert shown["k-retry"].breadcrumb == "k-retry"
    assert shown["k-retry"].source == "unknown"


def test_an_unknown_reference_is_shown_as_json(store: DbResultStore) -> None:
    store.begin(run_results())
    with store.engine.begin() as conn:  # an L3 reference the task loader does not know yet
        conn.execute(text("ALTER TABLE test_item DISABLE TRIGGER append_only"))
        conn.execute(
            text(
                "UPDATE test_item SET reference = CAST(:ref AS jsonb) "
                "WHERE question_kind = 'exists'"
            ).bindparams(ref='{"kind": "call", "symbol": "urllib3.request"}')
        )
        conn.execute(text("ALTER TABLE test_item ENABLE TRIGGER append_only"))
    shown = [i for i in store.load().items if i.kind == "exists"]
    assert shown[0].reference == '{"kind":"call","symbol":"urllib3.request"}'
    assert shown[0].symbol == "urllib3.util.Retry"  # from symbol_path without a subject


def test_a_run_not_begun_has_no_results_yet(store: DbResultStore, engine: Engine) -> None:
    from notinspec.db.results import RunNotStarted

    with pytest.raises(RunNotStarted, match="no results yet"):
        store.load()
    with pytest.raises(LookupError, match="not in the database") as unknown:
        DbResultStore(engine, "missing-run").load()
    assert not isinstance(unknown.value, RunNotStarted)


def test_begin_checks_the_run_and_its_items(store: DbResultStore, engine: Engine) -> None:
    with pytest.raises(LookupError, match="not in the database"):
        DbResultStore(engine, "missing-run").begin(replace(run_results(), run_id="missing-run"))
    with pytest.raises(ValueError, match="given to the store"):
        store.begin(replace(run_results(), run_id="other"))
    with pytest.raises(ValueError, match="belongs to urllib3"):
        store.begin(replace(run_results(), project="trio"))
    extra = replace(infos()[0], id="not-stored")
    with pytest.raises(ValueError, match="store the items first"):
        store.begin(replace(run_results(), items=(*infos(), extra)))
    store.begin(run_results())
    with pytest.raises(ValueError, match="not in the run"):
        store.add([replace(sample_results()[0], item_id="not-stored")])
    with pytest.raises(ValueError, match="not in the run"):
        store.add([replace(sample_results()[0], mode="retrieved")])
    assert store.load().results == ()  # a failed add writes nothing


def test_results_reference_the_golden_set_version(store: DbResultStore, engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        project = session.scalars(
            select(models.Project).where(models.Project.slug == "urllib3")
        ).one()
        snapshot = session.scalars(select(models.InputSnapshot)).first()
        assert snapshot is not None
        other = models.Project(slug="trio", name="trio")
        session.add(other)
        session.flush()
        version = models.GoldenSetVersion(
            project_id=project.id, input_snapshot_id=snapshot.id, generator_version=2
        )
        later = models.GoldenSetVersion(
            project_id=project.id, input_snapshot_id=snapshot.id, generator_version=3
        )
        foreign = models.GoldenSetVersion(
            project_id=other.id, input_snapshot_id=snapshot.id, generator_version=2
        )
        session.add_all([version, later, foreign])
        session.flush()
        ids = version.id, later.id, foreign.id

    with pytest.raises(ValueError, match="not a version of the run's project"):
        DbResultStore(engine, RUN, golden_set_version_id=ids[2]).begin(run_results())
    pinned = DbResultStore(engine, RUN, golden_set_version_id=ids[0])
    pinned.begin(run_results(sample_results()))
    with Session(engine) as session:
        stored = set(session.scalars(select(models.Result.golden_set_version_id)))
        run = session.scalars(select(models.Run).where(models.Run.public_id == RUN)).one()
    assert stored == {ids[0]} and run.golden_set_version_id == ids[0]
    with pytest.raises(ValueError, match="asks golden-set version"):
        DbResultStore(engine, RUN, golden_set_version_id=ids[1]).begin(run_results())
    DbResultStore(engine, RUN).begin(run_results())  # a resumed run without the ID keeps it
    assert pinned.load() == run_results(sample_results())


def test_a_run_begun_without_a_version_gets_none_later(
    store: DbResultStore, engine: Engine
) -> None:
    store.begin(run_results(sample_results()))  # no version: its results are candidates, NULL
    with Session(engine) as session, session.begin():
        project = session.scalars(
            select(models.Project).where(models.Project.slug == "urllib3")
        ).one()
        snapshot = session.scalars(select(models.InputSnapshot)).first()
        assert snapshot is not None
        version = models.GoldenSetVersion(
            project_id=project.id, input_snapshot_id=snapshot.id, generator_version=2
        )
        session.add(version)
        session.flush()
        version_id = version.id
    with pytest.raises(ValueError, match="began without a golden-set version"):
        DbResultStore(engine, RUN, golden_set_version_id=version_id).begin(run_results())
    with Session(engine) as session:
        assert set(session.scalars(select(models.Result.golden_set_version_id))) == {None}
