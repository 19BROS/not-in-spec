"""Migrations against a real Postgres (TEST_DATABASE_URL): schema, append-only guard, downgrade."""

import re
import secrets

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from notinspec.db import migrate, models
from notinspec.db.grants import grant_app_role


def test_upgrade_creates_every_table_of_the_models(engine: Engine) -> None:
    tables = set(inspect(engine).get_table_names())
    assert set(models.Base.metadata.tables) <= tables
    assert "alembic_version" in tables


def test_migrations_match_the_models(engine: Engine) -> None:
    """A change in models.py needs a migration (`notinspec db revision`)."""
    with engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        diff = compare_metadata(context, models.Base.metadata)
    assert diff == []


def test_every_append_only_table_has_the_trigger(engine: Engine) -> None:
    with engine.connect() as conn:
        found = conn.execute(
            text(
                "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "WHERE t.tgname = 'append_only' AND c.relnamespace = "
                "(SELECT oid FROM pg_namespace WHERE nspname = current_schema())"
            )
        ).scalars()
        assert set(found) == set(models.APPEND_ONLY)


def _review(engine: Engine) -> int:
    with Session(engine) as session, session.begin():
        project = models.Project(slug="lib", name="lib")
        session.add(project)
        session.flush()
        snapshot = models.InputSnapshot(project_id=project.id, input_hash="ih")
        session.add(snapshot)
        session.flush()
        item = models.TestItem(
            project_id=project.id,
            identity_key="key",
            level="L1",
            operator_version=1,
            format="python",
            difficulty="explicit-single-step",
            chunk_key="k1",
            reference={"kind": "default"},
            wording={"text": "What is the default?"},
            generator_version=1,
            input_snapshot_id=snapshot.id,
        )
        session.add(item)
        session.flush()
        decision = models.ReviewDecision(test_item_id=item.id, decision="approved", reviewer="auto")
        session.add(decision)
        session.flush()
        return decision.id


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE review_decision SET decision = 'rejected'",
        "DELETE FROM review_decision",
        "TRUNCATE review_decision CASCADE",
        "UPDATE test_item SET wording = '{}'",
        "DELETE FROM test_item",
    ],
)
def test_append_only_rows_cannot_change(engine: Engine, statement: str) -> None:
    _review(engine)
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text(statement))
    with engine.connect() as conn:  # still there, unchanged
        assert conn.execute(text("SELECT decision FROM review_decision")).scalar() == "approved"


def test_a_new_decision_is_a_new_row(engine: Engine) -> None:
    _review(engine)
    with engine.begin() as conn:
        item = conn.execute(text("SELECT id FROM test_item")).scalar()
        conn.execute(
            text(
                "INSERT INTO review_decision (test_item_id, decision, reviewer) "
                "VALUES (:item, 'rejected', 'pr-closed')"
            ),
            {"item": item},
        )
        latest = conn.execute(
            text("SELECT decision FROM review_decision ORDER BY id DESC LIMIT 1")
        ).scalar()
    assert latest == "rejected"


def test_checks_reject_unknown_values(engine: Engine) -> None:
    with pytest.raises(DBAPIError, match="ck_project|ck_run_trigger"), engine.begin() as conn:
        conn.execute(text("INSERT INTO project (slug, name) VALUES ('p', 'p')"))
        conn.execute(
            text(
                "INSERT INTO run (public_id, project_id, trigger, status, tool_version) "
                "SELECT 'r', id, 'webhook', 'done', '0' FROM project"
            )
        )


def test_category_check_lists_the_categories_of_the_models(engine: Engine) -> None:
    """`compare_metadata` does not compare CHECKs, so a missing migration would pass there."""
    with engine.connect() as conn:
        check = conn.scalar(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_result_error_category' "
                "AND conrelid = 'result'::regclass"
            )
        )
    assert set(re.findall(r"'([^']+)'", check)) == set(models.ERROR_CATEGORIES)


def test_llm_call_chunk_keys_leave_older_rows_unchanged(bare: Engine) -> None:
    """0004 changes no row of the append-only `llm_call`: rows logged before batching keep
    `chunk_keys = '{}'`; readers take `[chunk_key]` for them."""
    with bare.begin() as conn:
        migrate.upgrade(migrate.alembic_config(connection=conn), "0003")
        for chunk_key in ("k1", None):
            conn.execute(
                text(
                    "INSERT INTO llm_call (run_ref, role, chunk_key, model, prompt_hash, "
                    "request, created_at) VALUES ('r', 'claim-extractor', :chunk_key, 'm', "
                    "'ph', '{}', now())"
                ),
                {"chunk_key": chunk_key},
            )
        where = text("SELECT ctid::text FROM llm_call ORDER BY id")
        before = conn.execute(where).scalars().all()
        migrate.upgrade(migrate.alembic_config(connection=conn))
        after = conn.execute(where).scalars().all()
        keys = conn.execute(text("SELECT chunk_key, chunk_keys FROM llm_call ORDER BY id")).all()
    assert after == before  # an UPDATE would move the rows to a new ctid
    assert [tuple(k) for k in keys] == [("k1", []), (None, [])]
    with pytest.raises(DBAPIError, match="append-only"), bare.begin() as conn:
        conn.execute(text("UPDATE llm_call SET chunk_keys = '{}'"))


def test_hosted_retries_upgrade_from_claim_batches(bare: Engine) -> None:
    with bare.begin() as conn:
        config = migrate.alembic_config(connection=conn)
        migrate.upgrade(config, "0004")
        assert "chunk_keys" in {column["name"] for column in inspect(conn).get_columns("llm_call")}

        migrate.upgrade(config, "0005")
        assert MigrationContext.configure(conn).get_current_heads() == ("0005",)
        run_columns = {column["name"] for column in inspect(conn).get_columns("run")}
        assert {"evaluation_retry_at", "evaluation_stalled_passes"} <= run_columns

        migrate.downgrade(config, "0004")
        assert MigrationContext.configure(conn).get_current_heads() == ("0004",)
        assert "chunk_keys" in {column["name"] for column in inspect(conn).get_columns("llm_call")}
        run_columns = {column["name"] for column in inspect(conn).get_columns("run")}
        assert not {"evaluation_retry_at", "evaluation_stalled_passes"} & run_columns


def test_llm_call_role_check_lists_the_roles_of_the_models(engine: Engine) -> None:
    with engine.connect() as conn:
        check = conn.scalar(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_llm_call_role' AND conrelid = 'llm_call'::regclass"
            )
        )
    assert set(re.findall(r"'([^']+)'", check)) == set(models.LLM_ROLES)


def test_decision_role_upgrade_and_downgrade(bare: Engine) -> None:
    """0006 allows jev's `decision` calls; it changes only the CHECK."""
    insert = text(
        "INSERT INTO llm_call (run_ref, role, model, prompt_hash, request, created_at) "
        "VALUES ('r', 'decision', 'jev-openrouter', 'ph', '{}', now())"
    )
    with bare.begin() as conn:
        config = migrate.alembic_config(connection=conn)
        migrate.upgrade(config, "0005")
    with pytest.raises(DBAPIError, match="ck_llm_call_role"), bare.begin() as conn:
        conn.execute(insert)
    with bare.begin() as conn:
        config = migrate.alembic_config(connection=conn)
        migrate.upgrade(config, "0006")
        assert MigrationContext.configure(conn).get_current_heads() == ("0006",)
        migrate.downgrade(config, "0005")
        migrate.upgrade(config, "0006")
        conn.execute(insert)


def test_downgrade_removes_everything(bare: Engine) -> None:
    with bare.begin() as conn:
        config = migrate.alembic_config(connection=conn)
        migrate.upgrade(config)
        migrate.downgrade(config, "base")
    assert set(inspect(bare).get_table_names()) <= {"alembic_version"}


def test_grant_app_role_follows_the_models(engine: Engine, schema: str) -> None:
    role = f"test_app_{secrets.token_hex(4)}"
    with engine.begin() as conn:
        assert grant_app_role(conn, role) is False  # no such role yet: nothing happens
        try:
            conn.execute(text(f"CREATE ROLE {role} NOLOGIN"))
        except DBAPIError:
            pytest.skip("the test user may not create roles")
    try:
        with engine.begin() as conn:
            assert grant_app_role(conn, role) is True
            assert grant_app_role(conn, role) is True  # idempotent

            def can(table: str, privilege: str) -> bool:
                return bool(
                    conn.scalar(
                        text("SELECT has_table_privilege(:role, :table, :privilege)"),
                        {"role": role, "table": f"{schema}.{table}", "privilege": privilege},
                    )
                )

            for table in models.Base.metadata.tables:
                assert can(table, "SELECT") and can(table, "INSERT"), table
                mutable = table not in models.APPEND_ONLY
                assert can(table, "UPDATE") is mutable, table
                assert can(table, "DELETE") is mutable, table
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP OWNED BY {role}"))
            conn.execute(text(f"DROP ROLE {role}"))


def _docs_score(engine: Engine) -> None:
    """A project and a PR run with its docs score, one model's part of it and the model's state."""
    with Session(engine) as session, session.begin():
        project = models.Project(slug="lib", name="lib")
        session.add(project)
        session.flush()
        run = models.Run(
            public_id="pr-run", project_id=project.id, trigger="pull_request", status="done",
            tool_version="0",
        )  # fmt: skip
        session.add(run)
        session.flush()
        session.add(
            models.RunScore(
                run_id=run.id,
                z=-1.15,
                score=12,
                capped_by=None,
                hard=False,
                fails=False,
                threshold=5,
                baseline_items=300,
                models=[{"model": "qwen/qwen3.8-27b", "mode": "base", "version": "q"}],
                scoring_version=1,
            )  # fmt: skip
        )
        session.add(
            models.ScorePoint(
                run_id=run.id,
                model="qwen/qwen3.8-27b",
                mode="base",
                e=-0.111,
                se=0.096,
                z=-1.15,
                per_level={"L3": -0.111},
                count_a=12,
                count_b=0,
                count_removed=0,
                scoring_version=1,
            )  # fmt: skip
        )
        session.add(
            models.ModelState(project_id=project.id, model="qwen/qwen3.8-27b", state="calibrating")
        )


def test_docs_score_tables_accept_rows(engine: Engine) -> None:
    _docs_score(engine)
    with engine.connect() as conn:
        score = conn.execute(
            text("SELECT score, z, hard, fails, models, threshold, baseline_items FROM run_score")
        ).one()
        point = conn.execute(
            text("SELECT mode, count_a, per_level, scoring_version FROM score_point")
        ).one()
        state = conn.execute(text("SELECT state, at IS NOT NULL FROM model_state")).one()
    assert tuple(score[:4]) == (12, -1.15, False, False)
    assert score.models[0]["mode"] == "base"
    assert (score.threshold, score.baseline_items) == (5, 300)
    assert tuple(point) == ("base", 12, {"L3": -0.111}, 1)
    assert tuple(state) == ("calibrating", True)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE run_score SET score = 90",
        "DELETE FROM run_score",
        "TRUNCATE run_score CASCADE",
        "UPDATE score_point SET z = 0",
        "DELETE FROM score_point",
        "TRUNCATE score_point CASCADE",
        "UPDATE model_state SET state = 'retired'",
        "DELETE FROM model_state",
        "TRUNCATE model_state CASCADE",
    ],
)
def test_docs_score_rows_cannot_change(engine: Engine, statement: str) -> None:
    _docs_score(engine)
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text(statement))
    with engine.connect() as conn:  # still there, unchanged
        assert conn.execute(text("SELECT score FROM run_score")).scalar() == 12
        assert conn.execute(text("SELECT z FROM score_point")).scalar() == -1.15
        assert conn.execute(text("SELECT state FROM model_state")).scalar() == "calibrating"


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        ("INSERT INTO score_point (run_id, model, mode, per_level, count_a, count_b, "
         "count_removed, scoring_version) SELECT id, 'm', 'gold', '{}', 0, 0, 0, 1 FROM run",
         "ck_score_point_mode"),
        ("INSERT INTO score_point (run_id, model, mode, per_level, count_a, count_b, "
         "count_removed, scoring_version) "
         "SELECT id, 'qwen/qwen3.8-27b', 'base', '{}', 0, 0, 0, 1 FROM run",
         "uq_score_point_run_id_model_scoring_version"),
        ("INSERT INTO score_point (run_id, model, mode, per_level, count_a, count_b, "
         "count_removed) SELECT id, 'm', 'base', '{}', 0, 0, 0 FROM run", "scoring_version"),
        ("INSERT INTO run_score (run_id, score, hard, fails, threshold, models, "
         "scoring_version) SELECT id, 101, false, false, 5, '[]', 1 FROM run",
         "ck_run_score_score"),
        ("INSERT INTO run_score (run_id, hard, fails, threshold, models, scoring_version) "
         "SELECT id, false, false, 5, '[]', 1 FROM run", "uq_run_score_run_id"),
        ("INSERT INTO run_score (run_id, hard, fails, models, scoring_version) "
         "SELECT id, false, false, '[]', 1 FROM run", "threshold"),
        ("INSERT INTO model_state (project_id, model, state) "
         "SELECT id, 'm', 'active-ish' FROM project", "ck_model_state_state"),
    ],
)  # fmt: skip
def test_docs_score_checks(engine: Engine, statement: str, constraint: str) -> None:
    _docs_score(engine)
    with pytest.raises(DBAPIError, match=constraint), engine.begin() as conn:
        conn.execute(text(statement))


def test_score_point_keeps_one_row_per_scoring_version(engine: Engine) -> None:
    _docs_score(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO score_point (run_id, model, mode, per_level, count_a, count_b, "
                "count_removed, scoring_version) "
                "SELECT id, 'qwen/qwen3.8-27b', 'base', '{}', 0, 0, 0, 2 FROM run"
            )
        )
        versions = conn.execute(
            text("SELECT scoring_version FROM score_point ORDER BY scoring_version")
        ).scalars()
        assert list(versions) == [1, 2]


def test_project_calibration_is_off_unless_set_on(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO project (slug, name) VALUES ('p', 'p')"))
        conn.execute(text("INSERT INTO project (slug, name, calibration) VALUES ('q', 'q', 'on')"))
        rows = conn.execute(text("SELECT slug, calibration FROM project ORDER BY slug")).all()
    assert [tuple(row) for row in rows] == [("p", "off"), ("q", "on")]
    with pytest.raises(DBAPIError, match="ck_project_calibration"), engine.begin() as conn:
        conn.execute(text("INSERT INTO project (slug, name, calibration) VALUES ('r', 'r', 'yes')"))


_NIGHTLY = text(
    "INSERT INTO run (public_id, project_id, trigger, status, tool_version) "
    "SELECT 'n', id, 'nightly', 'done', '0' FROM project"
)


def test_nightly_runs_are_rejected(engine: Engine) -> None:
    assert "nightly" not in models.TRIGGERS
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO project (slug, name) VALUES ('p', 'p')"))
    with pytest.raises(DBAPIError, match="ck_run_trigger"), engine.begin() as conn:
        conn.execute(_NIGHTLY)


def test_docs_score_upgrade_and_downgrade(bare: Engine) -> None:
    """0008 adds the score tables and the switch and drops `nightly`; the downgrade undoes it."""
    with bare.begin() as conn:
        config = migrate.alembic_config(connection=conn)
        migrate.upgrade(config, "0007")
        conn.execute(text("INSERT INTO project (slug, name) VALUES ('p', 'p')"))
        migrate.upgrade(config, "0008")
        assert MigrationContext.configure(conn).get_current_heads() == ("0008",)
        tables = set(inspect(conn).get_table_names())
        assert {"run_score", "score_point", "model_state"} <= tables
        assert conn.execute(text("SELECT calibration FROM project")).scalar() == "off"

        migrate.downgrade(config, "0007")
        assert MigrationContext.configure(conn).get_current_heads() == ("0007",)
        tables = set(inspect(conn).get_table_names())
        assert not {"run_score", "score_point", "model_state"} & tables
        columns = {column["name"] for column in inspect(conn).get_columns("project")}
        assert "calibration" not in columns
        conn.execute(_NIGHTLY)  # allowed again


def test_docs_score_upgrade_refuses_existing_nightly_runs(bare: Engine) -> None:
    """No run is rewritten: with a `nightly` run in the table, 0008 stops."""
    with bare.begin() as conn:
        migrate.upgrade(migrate.alembic_config(connection=conn), "0007")
        conn.execute(text("INSERT INTO project (slug, name) VALUES ('p', 'p')"))
        conn.execute(_NIGHTLY)
    with pytest.raises(DBAPIError, match="trigger nightly"), bare.begin() as conn:
        migrate.upgrade(migrate.alembic_config(connection=conn), "0008")
    with bare.connect() as conn:  # still at 0007, the run unchanged
        assert MigrationContext.configure(conn).get_current_heads() == ("0007",)
        assert conn.execute(text("SELECT trigger FROM run")).scalar() == "nightly"


def test_score_calibration_upgrade_keeps_old_points_and_downgrades(bare: Engine) -> None:
    """0009 adds nullable columns to `score_point`: an older row keeps NULL and stays
    append-only; the downgrade drops them."""
    added = {"previous_run_id", "items", "mean_before", "m", "s", "steps"}
    with bare.begin() as conn:
        config = migrate.alembic_config(connection=conn)
        migrate.upgrade(config, "0008")
        conn.execute(text("INSERT INTO project (slug, name) VALUES ('p', 'p')"))
        conn.execute(
            text(
                "INSERT INTO run (public_id, project_id, trigger, status, tool_version) "
                "SELECT 'r', id, 'push', 'done', '0' FROM project"
            )
        )
        conn.execute(
            text(
                "INSERT INTO score_point (run_id, model, mode, per_level, count_a, count_b, "
                "count_removed, scoring_version) SELECT id, 'm', 'base', '{}', 0, 0, 0, 1 FROM run"
            )
        )
        migrate.upgrade(config, "0009")
        columns = {column["name"] for column in inspect(conn).get_columns("score_point")}
        assert added <= columns
        assert conn.execute(text("SELECT items, m FROM score_point")).one() == (None, None)
        migrate.downgrade(config, "0008")
        columns = {column["name"] for column in inspect(conn).get_columns("score_point")}
        assert not added & columns
    with pytest.raises(DBAPIError, match="append-only"), bare.begin() as conn:
        conn.execute(text("UPDATE score_point SET model = 'x'"))
