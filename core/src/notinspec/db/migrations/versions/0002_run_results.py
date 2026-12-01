# ruff: noqa: E501  (CHECK lists)
"""Run results (`notinspec.results`): models and levels of a run, and the `result` row in the
shape of `results.Result` (status, answer, score, evaluator, reason, tokens).

`result` is append-only and empty until now (nothing wrote results before this revision), so its
columns change in place. `parsed` goes: the evaluator's findings, the answer's CallRecord
included, are in `detail` (formerly `evaluation`).

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_CATEGORIES = "'success', 'wrong-symbol', 'wrong-arguments', 'hallucinated-api', 'deprecated-api', 'api-bypass', 'invalid-format', 'invented'"
NEW_CATEGORIES = f"{OLD_CATEGORIES}, 'wrong-answer'"


def upgrade() -> None:
    op.add_column(
        "run",
        sa.Column(
            "modes",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )
    op.create_table(
        "run_model",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "state IN ('done', 'stopped', 'unavailable')", name=op.f("ck_run_model_state")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_run_model_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_model")),
        sa.UniqueConstraint("run_id", "model", name=op.f("uq_run_model_run_id_model")),
    )
    op.create_table(
        "run_level",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("availability", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "availability IN ('available', 'not-implemented', 'no-items', 'skipped', 'failed', 'out-of-scope')",
            name=op.f("ck_run_level_availability"),
        ),
        sa.CheckConstraint(
            "level IN ('L0', 'L1', 'L2', 'L3', 'L4')", name=op.f("ck_run_level_level")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_run_level_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_level")),
        sa.UniqueConstraint("run_id", "level", name=op.f("uq_run_level_run_id_level")),
    )

    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM result)")):
        raise RuntimeError("result has rows: revision 0002 changes its columns and expects none")
    op.drop_column("result", "parsed")
    op.alter_column("result", "evaluation", new_column_name="detail")
    op.alter_column("result", "detail", nullable=False, server_default=sa.text("'{}'::jsonb"))
    op.alter_column("result", "evaluator_version", nullable=True)
    op.add_column("result", sa.Column("prompt_hash", sa.Text(), nullable=True))
    op.add_column("result", sa.Column("status", sa.Text(), nullable=False))
    op.add_column("result", sa.Column("option_order", postgresql.ARRAY(sa.Text()), nullable=True))
    op.add_column("result", sa.Column("answer", sa.Text(), nullable=True))
    op.add_column("result", sa.Column("score", sa.Double(), nullable=True))
    op.add_column("result", sa.Column("evaluator", sa.Text(), nullable=True))
    op.add_column("result", sa.Column("reason", sa.Text(), nullable=True))
    op.add_column("result", sa.Column("tokens_in", sa.Integer(), nullable=True))
    op.add_column("result", sa.Column("tokens_out", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_result_status"), "result", "status IN ('evaluated', 'not-evaluated', 'no-answer')"
    )
    op.drop_constraint(op.f("ck_result_error_category"), "result", type_="check")
    op.create_check_constraint(
        op.f("ck_result_error_category"),
        "result",
        f"error_category IS NULL OR error_category IN ({NEW_CATEGORIES})",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_result_error_category"), "result", type_="check")
    op.create_check_constraint(
        op.f("ck_result_error_category"),
        "result",
        f"error_category IS NULL OR error_category IN ({OLD_CATEGORIES})",
    )
    op.drop_constraint(op.f("ck_result_status"), "result", type_="check")
    for column in (
        "tokens_out",
        "tokens_in",
        "reason",
        "evaluator",
        "score",
        "answer",
        "option_order",
        "status",
        "prompt_hash",
    ):
        op.drop_column("result", column)
    op.alter_column("result", "evaluator_version", nullable=False)
    op.alter_column("result", "detail", nullable=True, server_default=None)
    op.alter_column("result", "detail", new_column_name="evaluation")
    op.add_column(
        "result", sa.Column("parsed", postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )
    op.drop_table("run_level")
    op.drop_table("run_model")
    op.drop_column("run", "modes")
