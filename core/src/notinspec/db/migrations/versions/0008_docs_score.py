"""Docs score (SPEC §7.1, docs/SCORING_PLAN.md §12 point 3): `run_score`, `score_point` and
`model_state`, the project's `calibration` switch, and no more `nightly` runs.

The three tables are append-only, with the trigger of migration 0001. The application role's
grants come from `notinspec db upgrade` (`db.grants`), computed from the models.
`project.calibration` is `off` for every existing project (SCORING_PLAN §5.3).

`run.trigger` loses `nightly`: the SPEC replaced nightly runs with sentinel items on main runs,
and no code ever wrote that value. The upgrade refuses to run while a `nightly` run exists, so
no run's history is rewritten; the downgrade allows the value again.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TRIGGERS = "'cli', 'pull_request', 'push', 'workflow_dispatch'"
OLD_TRIGGERS = f"{NEW_TRIGGERS}, 'nightly'"
APPEND_ONLY = ("run_score", "score_point", "model_state")


def upgrade() -> None:
    # in SQL, so `alembic upgrade --sql` prints it too
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM run WHERE trigger = 'nightly') THEN
                RAISE EXCEPTION 'runs with trigger nightly exist: decide what they are first';
            END IF;
        END
        $$
        """
    )
    _replace_trigger_check(NEW_TRIGGERS)

    op.add_column(
        "project",
        sa.Column("calibration", sa.Text(), server_default=sa.text("'off'"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_project_calibration"), "project", "calibration IN ('on', 'off')"
    )

    op.create_table(
        "run_score",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("z", sa.Double(), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("capped_by", sa.Text(), nullable=True),
        sa.Column("hard", sa.Boolean(), nullable=False),
        sa.Column("fails", sa.Boolean(), nullable=False),
        sa.Column("threshold", sa.Integer(), nullable=False),
        sa.Column("baseline_items", sa.Integer(), nullable=True),
        sa.Column("models", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("scoring_version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "score IS NULL OR score BETWEEN 0 AND 100", name=op.f("ck_run_score_score")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_run_score_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_score")),
        sa.UniqueConstraint("run_id", name=op.f("uq_run_score_run_id")),
    )
    op.create_table(
        "score_point",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("e", sa.Double(), nullable=True),
        sa.Column("se", sa.Double(), nullable=True),
        sa.Column("z", sa.Double(), nullable=True),
        sa.Column("per_level", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("count_a", sa.Integer(), nullable=False),
        sa.Column("count_b", sa.Integer(), nullable=False),
        sa.Column("count_removed", sa.Integer(), nullable=False),
        sa.Column("scoring_version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("mode IN ('base', 'calibrated')", name=op.f("ck_score_point_mode")),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_score_point_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_score_point")),
        sa.UniqueConstraint(
            "run_id",
            "model",
            "scoring_version",
            name=op.f("uq_score_point_run_id_model_scoring_version"),
        ),
    )
    op.create_table(
        "model_state",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column(
            "at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "state IN ('calibrating', 'active', 'retired')", name=op.f("ck_model_state_state")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["project.id"], name=op.f("fk_model_state_project_id_project")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_model_state")),
    )
    op.create_index(
        "ix_model_state_project_id_model", "model_state", ["project_id", "model"], unique=False
    )
    # SPEC §10: append-only like `result`; the function is migration 0001's
    for table in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION notinspec_append_only()"
        )
        op.execute(
            f"CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION notinspec_append_only()"
        )


def downgrade() -> None:
    op.drop_index("ix_model_state_project_id_model", table_name="model_state")
    op.drop_table("model_state")  # their triggers go with them
    op.drop_table("score_point")
    op.drop_table("run_score")
    op.drop_constraint(op.f("ck_project_calibration"), "project", type_="check")
    op.drop_column("project", "calibration")
    _replace_trigger_check(OLD_TRIGGERS)


def _replace_trigger_check(triggers: str) -> None:
    op.drop_constraint(op.f("ck_run_trigger"), "run", type_="check")
    op.create_check_constraint(op.f("ck_run_trigger"), "run", f"trigger IN ({triggers})")
