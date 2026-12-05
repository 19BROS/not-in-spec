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
