"""audit_logs carries activity columns in both init.sql and migration 0041 (BE-T15)."""

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_STATEMENTS = (
    "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS request_id VARCHAR(64)",
    "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS actor_kind VARCHAR(16) NOT NULL DEFAULT 'user'",
    "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS outcome VARCHAR(16)",
    "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'event'",
    "CREATE INDEX IF NOT EXISTS idx_audit_logs_request_id ON audit_logs(request_id) WHERE request_id IS NOT NULL",
    "chk_audit_logs_actor_kind",
    "chk_audit_logs_kind",
)


def test_init_sql_has_audit_logs_activity_columns():
    sql = (_ROOT / "db" / "init.sql").read_text(encoding="utf-8")
    for stmt in _STATEMENTS:
        assert stmt in sql, stmt


def test_migration_0041_matches_init_sql():
    path = _ROOT / "backend" / "migrations" / "versions" / "0041_audit_logs_activity.py"
    migration = path.read_text(encoding="utf-8")
    # Adjacent string literals are joined so the check does not depend on line wrapping.
    joined = migration.replace('"\n        "', "")
    for stmt in _STATEMENTS:
        assert stmt in joined, stmt
    assert 'down_revision: str | None = "0040"' in migration
