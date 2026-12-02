"""`llm_call.chunk_keys`: every chunk of a batched claim extraction request (`LlmCall.chunk_ids`),
in section order. `chunk_key` stays the first one.

`llm_call` is append-only, so no existing row is changed, not even to fill the new column:
adding a column with a default only changes the catalog (PostgreSQL 11+), and the trigger stays
on. Rows written before had one chunk per request and keep `chunk_keys = '{}'`; a reader takes
`[chunk_key]` for them when they have one.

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


def downgrade() -> None:
    op.drop_column("llm_call", "chunk_keys")
