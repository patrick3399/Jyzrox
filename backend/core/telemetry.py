"""Ephemeral trace tier (ADR 0031): RAM-only Valkey Streams, best effort.

Nothing here may block or fail the caller of ``add``. Entries are buffered
in-process and flushed every 250 ms as one pipelined XADD batch. When telemetry
is unreachable the batch is dropped and writes pause for 30 s.
"""

import asyncio
import contextlib
import json
import logging
import time
from collections import deque

from redis.asyncio import Redis

from core.config import settings

logger = logging.getLogger(__name__)

STREAM_MAXLEN: dict[str, int] = {"tr:http": 100_000, "tr:job": 50_000, "tr:log": 50_000}
_FLUSH_INTERVAL_S = 0.25
_BACKOFF_S = 30.0
_STOP_TIMEOUT_S = 5.0


class TelemetrySink:
    def __init__(self, url: str, buffer_max: int = 20_000) -> None:
        self.url = url
        self._buf: deque[tuple[str, str]] = deque(maxlen=buffer_max)
        self._client: Redis | None = None
        self._tail_client: Redis | None = None
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self._down_until = 0.0
        self._last_warning = float("-inf")
        self.dropped = 0

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def add(self, stream: str, entry: dict) -> None:
        if not self.enabled or time.monotonic() < self._down_until:
            self.dropped += 1
            return
        try:
            payload = json.dumps(entry, default=str, ensure_ascii=False)
            # A lone surrogate (undecodable file name) would fail the whole batch in redis-py.
            payload = payload.encode("utf-8", "replace").decode("utf-8")
        except Exception:
            self.dropped += 1
            return
        if len(self._buf) == self._buf.maxlen:
            self.dropped += 1
        self._buf.append((stream, payload))

    def client(self) -> Redis:
        if self._client is None:
            self._client = Redis.from_url(self.url, socket_timeout=2, socket_connect_timeout=2)
        return self._client

    def tail_client(self) -> Redis:
        """For blocking reads: a socket timeout would fire on every quiet stretch."""
        if self._tail_client is None:
            self._tail_client = Redis.from_url(
                self.url, socket_timeout=None, socket_connect_timeout=2, socket_keepalive=True
            )
        return self._tail_client

    def start(self) -> None:
        if self.enabled and self._task is None:
            self._stopping = asyncio.Event()
            self._task = asyncio.create_task(self._run(), name="telemetry-flush")

    async def stop(self) -> None:
        """Write what is buffered and close; never takes longer than the stop timeout."""
        task, self._task = self._task, None
        clients = [c for c in (self._client, self._tail_client) if c is not None]
        try:
            async with asyncio.timeout(_STOP_TIMEOUT_S):
                if task is not None:
                    self._stopping.set()
                    await task
                await self.flush()
                for client in clients:
                    with contextlib.suppress(Exception):
                        await client.aclose()
        except TimeoutError:
            self.dropped += len(self._buf)
            self._buf.clear()
            logger.warning("[telemetry] shutdown timed out, trace entries dropped")
        self._client = self._tail_client = None

    async def _run(self) -> None:
        while not self._stopping.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), _FLUSH_INTERVAL_S)
            await self.flush()

    async def flush(self) -> None:
        batch = [self._buf.popleft() for _ in range(len(self._buf))]
        if not batch:
            return
        if time.monotonic() < self._down_until:
            self.dropped += len(batch)
            return
        try:
            pipe = self.client().pipeline(transaction=False)
            for stream, payload in batch:
                pipe.xadd(stream, {"j": payload}, maxlen=STREAM_MAXLEN.get(stream, 50_000), approximate=True)
            await pipe.execute()
        except asyncio.CancelledError:
            self.dropped += len(batch)
            raise
        except Exception as exc:
            self.dropped += len(batch)
            now = time.monotonic()
            self._down_until = now + _BACKOFF_S
            if now - self._last_warning >= _BACKOFF_S:
                self._last_warning = now
                # Goes to stdout only: the trace handler skips this logger.
                logger.warning("[telemetry] unavailable, dropping trace for %ds: %s", _BACKOFF_S, exc)

    @staticmethod
    def _decode_id(entry_id: bytes | str) -> str:
        return entry_id.decode() if isinstance(entry_id, bytes) else entry_id

    def _decode(self, rows) -> list[tuple[str, dict]]:
        out = []
        for entry_id, fields in rows:
            raw = fields.get(b"j") or fields.get("j")
            try:
                out.append((self._decode_id(entry_id), json.loads(raw)))
            except ValueError, TypeError:
                continue
        return out

    async def read(self, stream: str, before: str | None, count: int) -> list[tuple[str, dict]]:
        rows = await self.client().xrevrange(stream, max=f"({before}" if before else "+", min="-", count=count)
        return self._decode(rows)

    async def last_id(self, stream: str) -> str:
        """Where a tail starts. ``$`` must not be re-sent: it skips what arrived between two reads."""
        rows = await self.client().xrevrange(stream, max="+", min="-", count=1)
        return self._decode_id(rows[0][0]) if rows else "0-0"

    async def tail(self, stream: str, last_id: str, block_ms: int) -> list[tuple[str, dict]]:
        result = await self.tail_client().xread({stream: last_id}, block=block_ms, count=200)
        return self._decode(result[0][1]) if result else []

    async def info(self) -> dict:
        client = self.client()
        memory = await client.info("memory")
        streams = {}
        for name in STREAM_MAXLEN:
            length = await client.xlen(name)
            oldest = self._decode(await client.xrange(name, min="-", max="+", count=1))
            streams[name] = {"length": length, "oldest_ts": oldest[0][1].get("ts") if oldest else None}
        return {"used_memory": memory.get("used_memory"), "streams": streams, "dropped": self.dropped}

    async def clear(self) -> int:
        return await self.client().delete(*STREAM_MAXLEN)


sink = TelemetrySink(settings.telemetry_url)
