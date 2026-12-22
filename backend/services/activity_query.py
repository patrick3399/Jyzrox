"""Read side of the activity log (ADR 0031). Portable SQL (Postgres + SQLite tests)."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import bindparam, text


@dataclass(frozen=True, slots=True)
class ActivityFilters:
    user_id: int | None = None
    action_prefix: str | None = None
    kind: str | None = None
    actor_kind: str | None = None
    outcome: str | None = None
    request_id: str | None = None
    resource_type: str | None = None
    before_id: int | None = None
    limit: int = 100


def _where(f: ActivityFilters) -> tuple[str, dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": f.limit}
    for column, value in (
        ("a.user_id", f.user_id),
        ("a.kind", f.kind),
        ("a.actor_kind", f.actor_kind),
        ("a.outcome", f.outcome),
        ("a.request_id", f.request_id),
        ("a.resource_type", f.resource_type),
    ):
        if value is not None:
            name = column.split(".")[1]
            clauses.append(f"{column} = :{name}")
            params[name] = value
    if f.action_prefix:
        clauses.append("a.action LIKE :action_prefix")
        params["action_prefix"] = f.action_prefix.replace("%", "") + "%"
    if f.before_id is not None:
        clauses.append("a.id < :before_id")
        params["before_id"] = f.before_id
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _details(value: Any) -> dict | None:
    if value is None or isinstance(value, dict):
        return value
    try:
        return json.loads(value)
    except ValueError, TypeError:
        return None


async def fetch_activity(session, f: ActivityFilters) -> list[dict]:
    where, params = _where(f)
    rows = (
        (
            await session.execute(
                text(
                    "SELECT a.id, a.created_at, a.kind, a.action, a.user_id, u.username, a.actor_kind, "
                    "a.resource_type, a.resource_id, a.details, a.ip_address, a.request_id, a.outcome "
                    "FROM audit_logs a LEFT JOIN users u ON u.id = a.user_id"
                    f"{where} ORDER BY a.id DESC LIMIT :limit"
                ),
                params,
            )
        )
        .mappings()
        .all()
    )

    gallery_ids = sorted(
        {int(r["resource_id"]) for r in rows if r["resource_type"] == "gallery" and (r["resource_id"] or "").isdigit()}
    )
    titles: dict[int, str] = {}
    if gallery_ids:
        result = await session.execute(
            text("SELECT id, title FROM galleries WHERE id IN :ids").bindparams(bindparam("ids", expanding=True)),
            {"ids": gallery_ids},
        )
        titles = {row.id: row.title for row in result}

    return [
        {
            "id": r["id"],
            "created_at": _iso(r["created_at"]),
            "kind": r["kind"],
            "action": r["action"],
            "user_id": r["user_id"],
            "username": r["username"],
            "actor_kind": r["actor_kind"],
            "resource_type": r["resource_type"],
            "resource_id": r["resource_id"],
            "resource_label": titles.get(int(r["resource_id"]))
            if r["resource_type"] == "gallery" and (r["resource_id"] or "").isdigit()
            else None,
            "details": _details(r["details"]),
            "ip": None if r["ip_address"] is None else str(r["ip_address"]),
            "request_id": r["request_id"],
            "outcome": r["outcome"],
        }
        for r in rows
    ]
