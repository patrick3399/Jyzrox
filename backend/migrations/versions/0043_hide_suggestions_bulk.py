"""hide_suggestions.hidden_in_bulk: hidden without the user looking at the image (ADR 0034)

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Same DDL as db/init.sql; idempotent.


def upgrade() -> None:
    op.execute("ALTER TABLE hide_suggestions ADD COLUMN IF NOT EXISTS hidden_in_bulk BOOLEAN NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE hide_suggestions DROP COLUMN IF EXISTS hidden_in_bulk")
