"""Activity log: durable who-did-what rows in audit_logs (ADR 0031).

Callers never wait on or fail because of the database: entries go into a bounded
in-process queue and a background task inserts them in batches twice a second.
"""

import asyncio
import ipaddress
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import text

from core.activity_policy import FAILED_EVENT_TYPES, http_outcome, should_record_http
from core.log_redaction import redact_secrets
from core.request_context import current_request_id
from core.request_middleware import HttpRecord

if TYPE_CHECKING:
    from core.events import Event

logger = logging.getLogger(__name__)

_DETAILS_MAX_BYTES = 4096
_PREVIEW_CHARS = 1000
_BATCH_MAX = 200
_FLUSH_INTERVAL_S = 0.5
_STOP_TIMEOUT_S = 5.0
_PRUNE_BATCH = 5000

# Error strings and progress text end up in event data, and may quote a URL or header.
_SECRET_PARAM = re.compile(
    r"(?i)\b(access_token|refresh_token|token|api_key|apikey|signature|sig|secret|sessid|phpsessid|"
    r"fanboxsessid|ipb_pass_hash|ipb_member_id|igneous|csrf_token|vault_session)=([^&\s;,\"']+)"
)
_SECRET_HEADER = re.compile(r"(?i)\b(bearer|basic|cookie:|set-cookie:)(\s+)([^\s\"',;]+)")
_SECRET_KEY = re.compile(r"(?i)password|passwd|secret|token|cookie|credential|authorization|api_?key|sessid")


@dataclass(slots=True)
class ActivityEntry:
    action: str
    kind: Literal["event", "http"] = "event"
    user_id: int | None = None
    actor_kind: Literal["user", "system"] = "user"
    resource_type: str | None = None
    resource_id: str | None = None
    details: dict[str, Any] | None = None
    ip: str | None = None
    request_id: str | None = None
    outcome: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: "***" if _SECRET_KEY.search(str(k)) and v else _redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact(v) for v in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    masked = redact_secrets(str(value))
    masked = _SECRET_PARAM.sub(r"\1=***", masked)
    return _SECRET_HEADER.sub(r"\1\2***", masked)


def _details_json(details: dict[str, Any] | None) -> str | None:
    if not details:
        return None
    raw = json.dumps(_redact(details), ensure_ascii=False)
    if len(raw.encode()) > _DETAILS_MAX_BYTES:
        raw = json.dumps({"truncated": True, "preview": raw[:_PREVIEW_CHARS]}, ensure_ascii=False)
    return raw


def _valid_ip(value: str | None) -> str | None:
    """The column is INET: anything else would reject the whole insert."""
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.split("%", 1)[0]))
    except ValueError:
        return None


_INSERT = text(
    "INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details, ip_address, "
    "created_at, request_id, actor_kind, outcome, kind) VALUES (:user_id, :action, :resource_type, "
    ":resource_id, CAST(:details AS jsonb), CAST(:ip AS inet), :created_at, :request_id, "
    ":actor_kind, :outcome, :kind)"
)


async def _write_batch(batch: list[ActivityEntry]) -> None:
    from core.database import async_session

    rows = [
        {
            "user_id": e.user_id,
            "action": e.action[:100],
            "resource_type": e.resource_type[:50] if e.resource_type else None,
            "resource_id": e.resource_id[:100] if e.resource_id else None,
            "details": _details_json(e.details),
            "ip": _valid_ip(e.ip),
            "created_at": e.created_at,
            "request_id": e.request_id,
            "actor_kind": e.actor_kind,
            "outcome": e.outcome,
            "kind": e.kind,
        }
        for e in batch
    ]
    async with async_session() as session:
        await session.execute(_INSERT, rows)
        await session.commit()


async def _database_reachable() -> bool:
    from core.database import async_session

    try:
        async with async_session() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        return False
    return True


def _reason(exc: Exception) -> str:
    # SQLAlchemy's str() appends the statement parameters; keep those out of stdout.
    cause = getattr(exc, "orig", None) or exc
    return f"{type(cause).__name__}: {str(cause).splitlines()[0][:200] if str(cause) else ''}"


class ActivityRecorder:
    def __init__(self, max_queue: int = 5000) -> None:
        self._queue: asyncio.Queue[ActivityEntry] = asyncio.Queue(maxsize=max_queue)
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.dropped = 0

    def record(self, entry: ActivityEntry) -> None:
        try:
            self._queue.put_nowait(entry)
        except asyncio.QueueFull:
            self.dropped += 1

    def start(self) -> None:
        if self._task is None:
            self._stopping = asyncio.Event()
            self._task = asyncio.create_task(self._run(), name="activity-recorder")

    async def stop(self) -> None:
        """Let the insert in flight finish, then write what is still queued.

        Each step is bounded so a hung database cannot block shutdown.
        """
        task, self._task = self._task, None
        try:
            if task is not None:
                self._stopping.set()
                await asyncio.wait_for(task, _STOP_TIMEOUT_S)
            await asyncio.wait_for(self.flush(), _STOP_TIMEOUT_S)
        except TimeoutError:
            logger.warning("[activity] shutdown timed out, %d entries not written", self._queue.qsize())

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await asyncio.wait_for(self._stopping.wait(), _FLUSH_INTERVAL_S)
            except TimeoutError:
                pass
            await self.flush()

    def _drain(self) -> list[ActivityEntry]:
        batch: list[ActivityEntry] = []
        while len(batch) < _BATCH_MAX:
            try:
                batch.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return batch

    async def flush(self) -> None:
        while batch := self._drain():
            try:
                await _write_batch(batch)
            except Exception as exc:
                lost = len(batch)
                # A deleted user or a bad value fails the whole insert: save the other rows.
                if len(batch) > 1 and await _database_reachable():
                    lost = await self._write_each(batch)
                if lost:
                    self.dropped += lost
                    logger.warning("[activity] dropped %d activity entries: %s", lost, _reason(exc))

    async def _write_each(self, batch: list[ActivityEntry]) -> int:
        """Insert row by row; returns how many could not be written."""
        lost = 0
        for index, entry in enumerate(batch):
            try:
                await _write_batch([entry])
            except Exception:
                lost += 1
                if not await _database_reachable():
                    return lost + len(batch) - index - 1
        return lost


recorder = ActivityRecorder()


def record(entry: ActivityEntry) -> None:
    recorder.record(entry)


def _safe_path(route: str, path: str) -> str:
    """The concrete path, with secret path parameters masked.

    A session ``token_prefix`` keeps the 8 characters the API identifies it by, even
    if a client sends the whole token; a ``token`` parameter is dropped entirely.
    """
    template, concrete = route.split("/"), path.split("/")
    if len(template) != len(concrete):
        return route
    for i, part in enumerate(template):
        if part == "{token_prefix}":
            concrete[i] = concrete[i][:8]
        elif part == "{token}":
            concrete[i] = "***"
    return "/".join(concrete)


def observe_http(rec: HttpRecord) -> None:
    """RequestContextMiddleware observer: one row per authenticated write."""
    if not should_record_http(rec.method, rec.route, rec.user_id):
        return
    record(
        ActivityEntry(
            action=f"http.{rec.method.lower()}",
            kind="http",
            user_id=rec.user_id,
            resource_type="route",
            resource_id=rec.route,
            details={"path": _safe_path(rec.route, rec.path), "status": rec.status, "duration_ms": rec.duration_ms},
            ip=rec.client_ip,
            request_id=rec.request_id,
            outcome=http_outcome(rec.status),
        )
    )


def record_event(event: Event) -> None:
    """Persist a bus event listed in PERSISTED_EVENT_TYPES."""
    value = event.event_type.value
    record(
        ActivityEntry(
            action=value,
            kind="event",
            user_id=event.actor_user_id,
            actor_kind="user" if event.actor_user_id is not None else "system",
            resource_type=event.resource_type,
            resource_id=None if event.resource_id is None else str(event.resource_id),
            details=event.data or None,
            request_id=current_request_id(),
            outcome="failed" if value in FAILED_EVENT_TYPES else "ok",
        )
    )


async def prune_activity(retention_days: int) -> int:
    """Delete rows older than ``retention_days`` in bounded batches; returns rows deleted."""
    if retention_days < 1:
        raise ValueError(f"retention_days must be at least 1, got {retention_days}")
    from core.database import async_session

    total = 0
    while True:
        async with async_session() as session:
            result = await session.execute(
                text(
                    "DELETE FROM audit_logs WHERE id IN (SELECT id FROM audit_logs "
                    "WHERE created_at < now() - make_interval(days => :days) ORDER BY id LIMIT :batch)"
                ),
                {"days": retention_days, "batch": _PRUNE_BATCH},
            )
            await session.commit()
        deleted = result.rowcount or 0
        total += deleted
        if deleted < _PRUNE_BATCH:
            return total
