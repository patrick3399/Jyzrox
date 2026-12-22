"""audit_logs: activity columns — request id, actor kind, outcome, row kind (ADR 0031)

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Same DDL as db/init.sql; idempotent, one statement per op.execute.


def upgrade() -> None:
    for stmt in (
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS request_id VARCHAR(64)",
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS actor_kind VARCHAR(16) NOT NULL DEFAULT 'user'",
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS outcome VARCHAR(16)",
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'event'",
        "CREATE INDEX IF NOT EXISTS idx_audit_logs_request_id ON audit_logs(request_id) WHERE request_id IS NOT NULL",
        "DO $$ BEGIN "
        "ALTER TABLE audit_logs ADD CONSTRAINT chk_audit_logs_actor_kind CHECK (actor_kind IN ('user', 'system')); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$",
        "DO $$ BEGIN "
        "ALTER TABLE audit_logs ADD CONSTRAINT chk_audit_logs_kind CHECK (kind IN ('event', 'http')); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$",
    ):
        op.execute(stmt)


def downgrade() -> None:
    for stmt in (
        "ALTER TABLE audit_logs DROP CONSTRAINT IF EXISTS chk_audit_logs_kind",
        "ALTER TABLE audit_logs DROP CONSTRAINT IF EXISTS chk_audit_logs_actor_kind",
        "DROP INDEX IF EXISTS idx_audit_logs_request_id",
        "ALTER TABLE audit_logs DROP COLUMN IF EXISTS kind",
        "ALTER TABLE audit_logs DROP COLUMN IF EXISTS outcome",
        "ALTER TABLE audit_logs DROP COLUMN IF EXISTS actor_kind",
        "ALTER TABLE audit_logs DROP COLUMN IF EXISTS request_id",
    ):
        op.execute(stmt)
