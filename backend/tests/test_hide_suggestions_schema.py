"""Migrations 0042 and 0043 and db/init.sql declare the same hide-suggestion schema (BE-T15)."""

import importlib.util
import re
from pathlib import Path
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def _normalise(sql: str) -> str:
    return re.sub(r"\s*([(),;])\s*", r"\1", re.sub(r"\s+", " ", sql)).strip()


@pytest.mark.parametrize(
    ("name", "previous"), [("0042_hide_suggestions", "0041"), ("0043_hide_suggestions_bulk", "0042")]
)
def test_init_sql_contains_every_statement_of_the_migration(name, previous):
    path = _ROOT / "backend" / "migrations" / "versions" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"migration_{previous}_next", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    statements: list[str] = []
    with patch.object(migration.op, "execute", statements.append, create=True):
        migration.upgrade()

    init_sql = _normalise((_ROOT / "db" / "init.sql").read_text(encoding="utf-8"))
    assert migration.down_revision == previous
    assert statements
    for stmt in statements:
        assert _normalise(stmt).removesuffix(";") in init_sql, stmt
