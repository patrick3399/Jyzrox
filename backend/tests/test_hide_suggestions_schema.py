"""Migration 0042 and db/init.sql declare the same hide-suggestion schema (BE-T15)."""

import importlib.util
import re
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]


def _normalise(sql: str) -> str:
    return re.sub(r"\s*([(),;])\s*", r"\1", re.sub(r"\s+", " ", sql)).strip()


def test_init_sql_contains_every_statement_of_migration_0042():
    path = _ROOT / "backend" / "migrations" / "versions" / "0042_hide_suggestions.py"
    spec = importlib.util.spec_from_file_location("migration_0042", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    statements: list[str] = []
    with patch.object(migration.op, "execute", statements.append, create=True):
        migration.upgrade()

    init_sql = _normalise((_ROOT / "db" / "init.sql").read_text(encoding="utf-8"))
    assert migration.down_revision == "0041"
    assert statements
    for stmt in statements:
        assert _normalise(stmt).removesuffix(";") in init_sql, stmt
