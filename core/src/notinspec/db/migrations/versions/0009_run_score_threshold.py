"""`run_score.threshold`: the fail threshold the score was judged against (SCRUM-112 part 4).

`fails` depends on the project's `thresholds.fail_below_score` at the time of the PR, and a
score is never recomputed, so the threshold is stored with it for the PR comment. `run_score`
is append-only and only the worker writes it, from this revision on; an existing row (none
were written before) gets the default 5.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "run_score",
        sa.Column("threshold", sa.Integer(), server_default=sa.text("5"), nullable=False),
    )
    op.alter_column("run_score", "threshold", server_default=None)


def downgrade() -> None:
    op.drop_column("run_score", "threshold")
