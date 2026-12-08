"""Docs score calibration, part B (docs/SCORING_PLAN.md §5.2, §8.2): the worker's replay job
of a new model (`calibration_replay`, mutable) and the sentinel items of main runs
(`sentinel_point`, append-only with the trigger of migration 0001).

The application role's grants come from `notinspec db upgrade` (`db.grants`), computed from
the models.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-08
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _created(name: str = "created_at") -> sa.Column[datetime]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "calibration_replay",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("runs", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("spent_usd", sa.Double(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        _created(),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'failed')", name=op.f("ck_calibration_replay_status")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["project.id"], name=op.f("fk_calibration_replay_project_id_project")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_calibration_replay")),
        sa.UniqueConstraint(
            "project_id", "model", name=op.f("uq_calibration_replay_project_id_model")
        ),
    )
    op.create_table(
        "sentinel_point",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("items", sa.Integer(), nullable=False),
        sa.Column("correct", sa.Double(), nullable=False),
        sa.Column("share", sa.Double(), nullable=False),
        sa.Column("z", sa.Double(), nullable=True),
        sa.Column("alert", sa.Boolean(), nullable=False),
        _created(),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_sentinel_point_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sentinel_point")),
        sa.UniqueConstraint("run_id", "model", name=op.f("uq_sentinel_point_run_id_model")),
    )
    # SPEC §10: append-only like `score_point`; the function is migration 0001's
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON sentinel_point "
        "FOR EACH ROW EXECUTE FUNCTION notinspec_append_only()"
    )
    op.execute(
        "CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON sentinel_point "
        "FOR EACH STATEMENT EXECUTE FUNCTION notinspec_append_only()"
    )


def downgrade() -> None:
    op.drop_table("sentinel_point")  # its triggers go with it
    op.drop_table("calibration_replay")
