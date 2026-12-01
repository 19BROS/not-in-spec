"""Persist hosted evaluation retry schedules and terminal provider errors.

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("run", sa.Column("evaluation_retry_at", sa.DateTime(timezone=True)))
    op.add_column(
        "run",
        sa.Column("evaluation_stalled_passes", sa.Integer(), server_default="0", nullable=False),
    )
    _error_kinds("'input', 'internal', 'provider'")


def downgrade() -> None:
    op.execute("UPDATE run SET error_kind = 'internal' WHERE error_kind = 'provider'")
    _error_kinds("'input', 'internal'")
    op.drop_column("run", "evaluation_stalled_passes")
    op.drop_column("run", "evaluation_retry_at")


def _error_kinds(kinds: str) -> None:
    name = op.f("ck_run_error_kind")
    op.drop_constraint(name, "run", type_="check")
    op.create_check_constraint(name, "run", f"error_kind IS NULL OR error_kind IN ({kinds})")
