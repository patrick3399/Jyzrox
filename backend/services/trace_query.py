"""Filter and group trace entries read from the telemetry streams (ADR 0031)."""

import logging
from dataclasses import dataclass

_LEVELS = {name: logging.getLevelName(name) for name in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")}


@dataclass(frozen=True, slots=True)
class TraceFilters:
    level: str | None = None  # floor, tr:log
    logger: str | None = None  # prefix, tr:log
    search: str | None = None  # substring of msg (log) / path (http) / fn (job)
    method: str | None = None
    route: str | None = None  # prefix of route or path
    status_min: int | None = None
    min_ms: float | None = None
    user_id: int | None = None
    fn: str | None = None
    rid: str | None = None


def matches(stream: str, e: dict, f: TraceFilters) -> bool:
    if f.rid and e.get("rid") != f.rid:
        return False
    if stream == "tr:log":
        if f.level and _LEVELS.get(e.get("level", ""), 0) < _LEVELS.get(f.level, 0):
            return False
        if f.logger and not str(e.get("logger", "")).startswith(f.logger):
            return False
        return not f.search or f.search.lower() in str(e.get("msg", "")).lower()
    if f.min_ms is not None and (e.get("dur_ms") or 0) < f.min_ms:
        return False
    if stream == "tr:job":
        if f.fn and e.get("fn") != f.fn:
            return False
        return not f.search or f.search.lower() in str(e.get("fn", "")).lower()
    if f.method and e.get("method") != f.method:
        return False
    if f.route and not (str(e.get("route") or "").startswith(f.route) or str(e.get("path", "")).startswith(f.route)):
        return False
    if f.status_min is not None and (e.get("status") or 0) < f.status_min:
        return False
    if f.user_id is not None and e.get("user_id") != f.user_id:
        return False
    return not f.search or f.search.lower() in str(e.get("path", "")).lower()


async def scan_trace(
    stream: str,
    f: TraceFilters,
    before: str | None,
    limit: int,
    scan_cap: int = 20_000,
    chunk: int = 1000,
) -> dict:
    """Newest first from ``before`` (exclusive); ``next_before`` is None at the end of the stream."""
    from core.telemetry import sink

    items: list[dict] = []
    scanned = 0
    cursor = before
    exhausted = False
    while len(items) < limit and scanned < scan_cap:
        rows = await sink.read(stream, before=cursor, count=chunk)
        if not rows:
            exhausted = True
            break
        for entry_id, entry in rows:
            scanned += 1
            cursor = entry_id
            if matches(stream, entry, f):
                items.append({"id": entry_id, **entry})
                if len(items) == limit:
                    break
    return {"items": items, "next_before": None if exhausted else cursor, "scanned": scanned}


def group_issues(entries: list[dict]) -> list[dict]:
    """WARNING+ records grouped by logger, level and message template, most recent first."""
    groups: dict[tuple, dict] = {}
    for e in entries:
        if _LEVELS.get(e.get("level", ""), 0) < logging.WARNING:
            continue
        key = (e.get("logger"), e.get("level"), e.get("tpl") or e.get("msg"))
        ts = e.get("ts") or 0
        repeats = e.get("repeats")
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "logger": e.get("logger"),
                "level": e.get("level"),
                "tpl": key[2],
                "count": 0,
                "first_ts": ts,
                "last_ts": ts,
                "sample": None,
                "exc": None,
            }
        # A repeat summary stands for that many records and has no message of its own.
        g["count"] += repeats or 1
        g["first_ts"] = min(g["first_ts"], ts)
        g["last_ts"] = max(g["last_ts"], ts)
        if not repeats:
            if g["sample"] is None:
                g["sample"] = e.get("msg")
            g["exc"] = g["exc"] or e.get("exc")
    for g in groups.values():
        g["sample"] = g["sample"] or g["tpl"]
    return sorted(groups.values(), key=lambda g: g["last_ts"], reverse=True)
