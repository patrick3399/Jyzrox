"""hide suggestions: api token scope, hide_suggestions, image_keeps (ADR 0034)

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Same DDL as db/init.sql; idempotent, one statement per op.execute.


def upgrade() -> None:
    for stmt in (
        "ALTER TABLE api_tokens ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'full'",
        "DO $$ BEGIN "
        "ALTER TABLE api_tokens ADD CONSTRAINT ck_api_tokens_scope CHECK (scope IN ('full', 'suggestions')); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$",
        "CREATE TABLE IF NOT EXISTS hide_suggestions ("
        "image_id BIGINT PRIMARY KEY REFERENCES images(id) ON DELETE CASCADE, "
        "blob_sha256 TEXT NOT NULL, "
        "score REAL NOT NULL CONSTRAINT ck_hide_suggestions_score CHECK (score >= 0 AND score <= 1), "
        "reason TEXT, "
        "provider TEXT NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE INDEX IF NOT EXISTS idx_hide_suggestions_score ON hide_suggestions (score DESC, image_id)",
        "CREATE TABLE IF NOT EXISTS image_keeps ("
        "image_id BIGINT PRIMARY KEY REFERENCES images(id) ON DELETE CASCADE, "
        "blob_sha256 TEXT NOT NULL, "
        "user_id BIGINT REFERENCES users(id) ON DELETE SET NULL, "
        "decided_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE INDEX IF NOT EXISTS idx_image_keeps_user_id ON image_keeps (user_id) WHERE user_id IS NOT NULL",
    ):
        op.execute(stmt)


def downgrade() -> None:
    for stmt in (
        "DROP TABLE IF EXISTS image_keeps",
        "DROP TABLE IF EXISTS hide_suggestions",
        "ALTER TABLE api_tokens DROP CONSTRAINT IF EXISTS ck_api_tokens_scope",
        "ALTER TABLE api_tokens DROP COLUMN IF EXISTS scope",
    ):
        op.execute(stmt)
