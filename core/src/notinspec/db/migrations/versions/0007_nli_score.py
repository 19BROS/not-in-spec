"""`nli_score`: NLI scores reused across runs (`nli.cache`, SPEC §6.4, SCRUM-105).

A new append-only table, with the trigger of migration 0001. The application role's grants come
from `notinspec db upgrade` (`db.grants`), computed from the models. No existing row changes.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "nli_score",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("score_version", sa.Text(), nullable=False),
        sa.Column("decision_rule", sa.Text(), nullable=False),
        sa.Column("section", sa.Text(), nullable=True),
        sa.Column("premise", sa.Text(), nullable=False),
        sa.Column("hypothesis", sa.Text(), nullable=False),
        sa.Column("entailment", sa.Double(), nullable=False),
        sa.Column("neutral", sa.Double(), nullable=False),
        sa.Column("contradiction", sa.Double(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("answered_model", sa.Text(), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=True),
        sa.Column("run_ref", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_nli_score_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nli_score")),
    )
    op.create_index(op.f("ix_nli_score_key_hash"), "nli_score", ["key_hash"], unique=False)
    # SPEC §10: append-only like `claim_answer`; the function is migration 0001's
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON nli_score "
        "FOR EACH ROW EXECUTE FUNCTION notinspec_append_only()"
    )
    op.execute(
        "CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON nli_score "
        "FOR EACH STATEMENT EXECUTE FUNCTION notinspec_append_only()"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_nli_score_key_hash"), table_name="nli_score")
    op.drop_table("nli_score")  # its triggers go with it
