"""`llm_call.chunk_keys`: every chunk of a batched claim extraction request (`LlmCall.chunk_ids`),
in section order. `chunk_key` stays the first one.

Rows written before have one chunk per request, so they get `[chunk_key]` (or `{}` without one).
`llm_call` is append-only: the trigger is off only for this backfill of the new column, inside
the migration's transaction (`ALTER TABLE` locks the table); no existing value changes.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "llm_call",
        sa.Column(
            "chunk_keys",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )
    op.execute("ALTER TABLE llm_call DISABLE TRIGGER append_only")
    op.execute("UPDATE llm_call SET chunk_keys = ARRAY[chunk_key] WHERE chunk_key IS NOT NULL")
    op.execute("ALTER TABLE llm_call ENABLE TRIGGER append_only")


def downgrade() -> None:
    op.drop_column("llm_call", "chunk_keys")
