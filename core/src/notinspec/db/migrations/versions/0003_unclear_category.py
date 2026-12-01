# ruff: noqa: E501  (CHECK lists)
"""Result category `unclear` (`notinspec.results`): an L2 answer that NLI scores `neutral`.

The downgrade fails while `result` has `unclear` rows: they are append-only, so they are never
rewritten to another category.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-30
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_CATEGORIES = "'success', 'wrong-symbol', 'wrong-arguments', 'hallucinated-api', 'deprecated-api', 'api-bypass', 'invalid-format', 'invented', 'wrong-answer'"
NEW_CATEGORIES = f"{OLD_CATEGORIES}, 'unclear'"


def upgrade() -> None:
    _replace_check(NEW_CATEGORIES)


def downgrade() -> None:
    _replace_check(OLD_CATEGORIES)


def _replace_check(categories: str) -> None:
    op.drop_constraint(op.f("ck_result_error_category"), "result", type_="check")
    op.create_check_constraint(
        op.f("ck_result_error_category"),
        "result",
        f"error_category IS NULL OR error_category IN ({categories})",
    )
