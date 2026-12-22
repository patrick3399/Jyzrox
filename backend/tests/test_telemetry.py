"""Trace sink: best effort, never blocks, backs off when telemetry is down (ADR 0031)."""

import asyncio
import json
import logging
import time
from unittest.mock import AsyncMock, MagicMock

from core import telemetry
from core.telemetry import STREAM_MAXLEN, TelemetrySink


def _client_with_pipeline(execute):
    pipe = MagicMock()
    pipe.execute = execute
    client = MagicMock()
    client.pipeline = MagicMock(return_value=pipe)
    client.aclose = AsyncMock()
    return client, pipe


async def _hang(*args, **kwargs):
    await asyncio.sleep(3600)


def test_disabled_sink_drops_without_buffering():
    sink = TelemetrySink("")
    sink.add("tr:log", {"msg": "x"})
    assert sink.dropped == 1 and not sink._buf


async def test_flush_sends_one_pipelined_capped_xadd_per_entry():
    sink = TelemetrySink("redis://t")
    sink._client, pipe = _client_with_pipeline(AsyncMock(return_value=[]))
    sink.add("tr:http", {"status": 200})
    sink.add("tr:log", {"msg": "hi"})
    await sink.flush()
    calls = pipe.xadd.call_args_list
    assert [c.args[0] for c in calls] == ["tr:http", "tr:log"]
    assert json.loads(calls[0].args[1]["j"]) == {"status": 200}
    assert calls[0].kwargs == {"maxlen": STREAM_MAXLEN["tr:http"], "approximate": True}
    assert not sink._buf


async def test_failed_flush_drops_the_batch_and_pauses_writes():
    sink = TelemetrySink("redis://t")
    sink._client, _ = _client_with_pipeline(AsyncMock(side_effect=ConnectionError("down")))
    sink.add("tr:log", {"msg": "a"})
    await sink.flush()
    assert sink.dropped == 1
    sink.add("tr:log", {"msg": "b"})
    assert sink.dropped == 2 and not sink._buf


async def test_repeated_failures_warn_at_most_once_per_window(caplog):
    sink = TelemetrySink("redis://t")
    sink._client, _ = _client_with_pipeline(AsyncMock(side_effect=ConnectionError("down")))
    with caplog.at_level(logging.WARNING, logger="core.telemetry"):
        for _ in range(3):
            sink._down_until = 0.0
            sink.add("tr:log", {"msg": "a"})
            await sink.flush()
    assert len([r for r in caplog.records if r.name == "core.telemetry"]) == 1


def test_full_buffer_drops_oldest_and_counts():
    sink = TelemetrySink("redis://t", buffer_max=2)
    for i in range(3):
        sink.add("tr:log", {"i": i})
    assert sink.dropped == 1
    assert [json.loads(p)["i"] for _, p in sink._buf] == [1, 2]


def test_add_never_raises_and_counts_an_unserialisable_entry():
    sink = TelemetrySink("redis://t")
    loop: dict = {}
    loop["self"] = loop
    sink.add("tr:log", loop)
    assert sink.dropped == 1 and not sink._buf


def test_entry_with_an_undecodable_filename_cannot_fail_the_whole_batch():
    """NFS file names can carry surrogate escapes, which redis-py cannot encode."""
    sink = TelemetrySink("redis://t")
    sink.add("tr:log", {"msg": "bad \udcff name"})
    sink._buf[0][1].encode("utf-8")


async def test_read_returns_newest_first_from_an_exclusive_cursor():
    sink = TelemetrySink("redis://t")
    sink._client = MagicMock()
    sink._client.xrevrange = AsyncMock(return_value=[(b"2-0", {b"j": b'{"a": 2}'}), (b"1-0", {b"j": b'{"a": 1}'})])
    rows = await sink.read("tr:log", before="3-0", count=2)
    sink._client.xrevrange.assert_awaited_once_with("tr:log", max="(3-0", min="-", count=2)
    assert rows == [("2-0", {"a": 2}), ("1-0", {"a": 1})]


async def test_tail_uses_a_client_without_a_socket_timeout():
    """A blocking XREAD longer than the socket timeout raises on a quiet stream."""
    sink = TelemetrySink("redis://localhost:1")
    write = sink.client().connection_pool.connection_kwargs
    tail = sink.tail_client().connection_pool.connection_kwargs
    assert write["socket_timeout"] == 2
    assert tail["socket_timeout"] is None and tail["socket_connect_timeout"] == 2
    await sink.stop()


async def test_last_id_of_an_empty_stream_is_zero_not_dollar():
    sink = TelemetrySink("redis://t")
    sink._client = MagicMock()
    sink._client.xrevrange = AsyncMock(side_effect=[[], [(b"7-1", {b"j": b"{}"})]])
    assert await sink.last_id("tr:log") == "0-0"
    assert await sink.last_id("tr:log") == "7-1"


async def test_stop_is_bounded_when_telemetry_hangs(monkeypatch):
    monkeypatch.setattr(telemetry, "_STOP_TIMEOUT_S", 0.3)
    sink = TelemetrySink("redis://t")
    client, _ = _client_with_pipeline(AsyncMock(side_effect=_hang))
    client.aclose = AsyncMock(side_effect=_hang)
    sink._client = client
    sink.start()
    sink.add("tr:log", {"msg": "a"})
    await asyncio.sleep(0.35)  # the flush task is now stuck in execute()
    sink.add("tr:log", {"msg": "b"})

    started = time.monotonic()
    await sink.stop()

    assert time.monotonic() - started < 2
    assert sink.dropped == 2 and not sink._buf


async def test_stop_writes_what_is_still_buffered():
    sink = TelemetrySink("redis://t")
    client, pipe = _client_with_pipeline(AsyncMock(return_value=[]))
    sink._client = client
    sink.start()
    sink.add("tr:log", {"msg": "last"})
    await sink.stop()
    assert pipe.xadd.call_count == 1
    client.aclose.assert_awaited_once()
