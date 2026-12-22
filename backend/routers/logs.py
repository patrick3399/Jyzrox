"""Log level and trace viewer endpoints (admin only)."""

import contextlib
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from redis.exceptions import RedisError

from core.auth import require_role
from core.events import EventType, emit_safe
from core.log_handler import read_log_level, set_log_level
from core.log_redaction import redact_secrets
from core.telemetry import sink
from services.trace_query import TraceFilters, group_issues, scan_trace

logger = logging.getLogger(__name__)
router = APIRouter(tags=["logs"])

_admin = require_role("admin")

_STREAMS = {"http": "tr:http", "job": "tr:job", "log": "tr:log"}
_ISSUE_SCAN_CAP = 20_000


def _require_telemetry() -> None:
    if not sink.enabled:
        raise HTTPException(status_code=503, detail="telemetry_disabled")


@contextlib.contextmanager
def _telemetry_errors():
    """An unreachable trace tier is a 503 the page can name, not a server error."""
    try:
        yield
    except (RedisError, OSError, TimeoutError) as exc:
        raise HTTPException(status_code=503, detail="telemetry_unavailable") from exc


# ── Request models ────────────────────────────────────────────────────


class LogLevelPatch(BaseModel):
    source: Literal["api", "worker"]
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


# ── Endpoints ─────────────────────────────────────────────────────────


@router.get("/levels")
async def get_log_levels(_: dict = Depends(_admin)):
    """Return current log level for each source (api, worker)."""
    return {
        "levels": {
            "api": await read_log_level("api"),
            "worker": await read_log_level("worker"),
        }
    }


@router.patch("/levels")
async def patch_log_level(req: LogLevelPatch, auth: dict = Depends(_admin)):
    """Update log level for a source and emit an audit event."""
    await set_log_level(req.source, req.level)

    # For the API process, apply immediately without waiting for pub/sub round-trip
    if req.source == "api":
        logging.getLogger().setLevel(req.level)

    await emit_safe(
        EventType.LOG_LEVEL_CHANGED,
        actor_user_id=auth["user_id"],
        resource_type="log_level",
        source=req.source,
        level=req.level,
    )
    return {"source": req.source, "level": req.level}


@router.get("/trace")
async def get_trace(
    stream: Literal["http", "job", "log"] = "log",
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] | None = None,
    logger_prefix: str | None = Query(default=None, alias="logger", max_length=100),
    search: str | None = Query(default=None, max_length=200),
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"] | None = None,
    route: str | None = Query(default=None, max_length=200),
    status_min: int | None = Query(default=None, ge=100, le=599),
    min_ms: float | None = Query(default=None, ge=0),
    user_id: int | None = Query(default=None, ge=1),
    fn: str | None = Query(default=None, max_length=100),
    rid: str | None = Query(default=None, max_length=64),
    before: str | None = Query(default=None, max_length=40, pattern=r"^\d+-\d+$"),
    limit: int = Query(default=200, ge=1, le=1000),
    _: dict = Depends(_admin),
):
    """Trace entries of one stream, newest first; pass ``next_before`` back for older ones."""
    _require_telemetry()
    filters = TraceFilters(
        level=level,
        logger=logger_prefix,
        search=search,
        method=method,
        route=route,
        status_min=status_min,
        min_ms=min_ms,
        user_id=user_id,
        fn=fn,
        rid=rid,
    )
    with _telemetry_errors():
        return await scan_trace(_STREAMS[stream], filters, before, limit)


@router.get("/issues")
async def get_issues(_: dict = Depends(_admin)):
    """WARNING+ records still in the trace tier, grouped."""
    _require_telemetry()
    entries: list[dict] = []
    before = None
    with _telemetry_errors():
        while len(entries) < _ISSUE_SCAN_CAP:
            rows = await sink.read("tr:log", before=before, count=2000)
            if not rows:
                break
            entries.extend(e for _, e in rows)
            before = rows[-1][0]
    return {"issues": group_issues(entries), "scanned": len(entries)}


@router.get("/telemetry")
async def get_telemetry(_: dict = Depends(_admin)):
    """State of the trace tier; ``dropped`` counts this API process only."""
    if not sink.enabled:
        return {"enabled": False}
    try:
        return {"enabled": True, **(await sink.info())}
    except Exception as exc:
        return {"enabled": True, "error": redact_secrets(str(exc)) or type(exc).__name__}


@router.delete("/")
async def clear_logs(_: dict = Depends(_admin)):
    """Delete the trace streams."""
    _require_telemetry()
    with _telemetry_errors():
        return {"status": "ok", "deleted": await sink.clear()}
