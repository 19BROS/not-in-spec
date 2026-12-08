"""Docs score calibration (SPEC §7.1, docs/SCORING_PLAN.md §12 point 6): what a main run's
calibration step, the docs index and a calibrated PR point need on `score_point`.

- `previous_run_id`: the run a point compares with (a PR's baseline, a main run's previous
  main run);
- `items`, `mean_before`: the share of touched items and `p̄_{t−1}` of the docs index (§7);
- `m`, `s`, `steps`: the calibration a calibrated point was scored against (§5.2).

All nullable without a default: adding them only changes the catalog, and the append-only
trigger of 0008 stays on. No existing row changes; rows stored before keep NULL. No new table,
so the grants (`db.grants`) do not change.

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

FK = op.f("fk_score_point_previous_run_id_run")
COLUMNS = ("previous_run_id", "items", "mean_before", "m", "s", "steps")


def upgrade() -> None:
    op.add_column("score_point", sa.Column("previous_run_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(FK, "score_point", "run", ["previous_run_id"], ["id"])
    op.add_column("score_point", sa.Column("items", sa.Integer(), nullable=True))
    op.add_column("score_point", sa.Column("mean_before", sa.Double(), nullable=True))
    op.add_column("score_point", sa.Column("m", sa.Double(), nullable=True))
    op.add_column("score_point", sa.Column("s", sa.Double(), nullable=True))
    op.add_column("score_point", sa.Column("steps", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_constraint(FK, "score_point", type_="foreignkey")
    for column in reversed(COLUMNS):
        op.drop_column("score_point", column)
