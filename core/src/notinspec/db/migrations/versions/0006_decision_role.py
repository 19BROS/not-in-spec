"""`llm_call.role` `decision`: jev, the NLI since 2026-12-03 (SPEC §8, docs/JEV_MIGRATION.md).

Only the CHECK changes; no row is touched (`llm_call` is append-only). The downgrade fails while
`llm_call` has `decision` rows: they are never deleted.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_ROLES = "'model-under-test', 'claim-extractor', 'task-writer', 'round-trip-solver', 'judge'"
NEW_ROLES = f"{OLD_ROLES}, 'decision'"


def upgrade() -> None:
    _replace_check(NEW_ROLES)


def downgrade() -> None:
    _replace_check(OLD_ROLES)


def _replace_check(roles: str) -> None:
    op.drop_constraint(op.f("ck_llm_call_role"), "llm_call", type_="check")
    op.create_check_constraint(op.f("ck_llm_call_role"), "llm_call", f"role IN ({roles})")
