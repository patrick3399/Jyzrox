"""Admin WebSocket tail of tr:log (ADR 0031)."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from core.telemetry import sink
from routers import ws as ws_router


@pytest.fixture(autouse=True)
def enabled_sink(monkeypatch):
    monkeypatch.setattr(sink, "url", "redis://t")
    monkeypatch.setattr(ws_router, "_LOG_TAIL_RETRY_S", 0)


async def _run_listener(ws, tail_results, last_id):
    tail = AsyncMock(side_effect=[*tail_results, asyncio.CancelledError()])
    with (
        patch.object(sink, "tail", tail),
        patch.object(sink, "last_id", last_id),
        pytest.raises(asyncio.CancelledError),
    ):
        await ws_router._log_stream_listener(ws)
    return [c.args[1] for c in tail.await_args_list]


async def test_tail_keeps_its_position_across_quiet_reads_and_errors():
    """Re-sending "$" would skip every line written between two reads."""
    ws = AsyncMock()
    last_id = AsyncMock(return_value="4-0")
    ids = await _run_listener(
        ws,
        [[], ConnectionError("blip"), [("5-0", {"msg": "a"})], [], [("6-0", {"msg": "b"})]],
        last_id,
    )
    assert ids == ["4-0", "4-0", "4-0", "5-0", "5-0", "6-0"]
    last_id.assert_awaited_once_with("tr:log")
    sent = [json.loads(c.args[0]) for c in ws.send_text.await_args_list]
    assert sent == [
        {"type": "log_entry", "log": {"id": "5-0", "msg": "a"}},
        {"type": "log_entry", "log": {"id": "6-0", "msg": "b"}},
    ]


async def test_tail_waits_for_telemetry_to_learn_its_starting_position():
    last_id = AsyncMock(side_effect=[ConnectionError("down"), "0-0"])
    assert await _run_listener(AsyncMock(), [], last_id) == ["0-0"]


@pytest.mark.parametrize(
    ("url", "role", "tails"), [("", "admin", 0), ("redis://t", "admin", 1), ("redis://t", "member", 0)]
)
async def test_log_tail_runs_only_for_admins_with_telemetry(monkeypatch, url, role, tails):
    """A listener that returns at once would end asyncio.wait and close the whole socket."""
    monkeypatch.setattr(sink, "url", url)
    started = []
    disconnected = asyncio.Event()

    async def listener(ws):
        started.append(ws)
        await asyncio.Event().wait()

    async def forever(*args):
        await asyncio.Event().wait()

    async def receiver(ws):
        await asyncio.sleep(0.01)
        disconnected.set()

    ws = AsyncMock()
    ws.headers, ws.client = {}, None
    with (
        patch.object(ws_router, "_validate_ws_session", AsyncMock(return_value=("1", role))),
        patch.object(ws_router, "_pubsub_listener", forever),
        patch.object(ws_router, "_ping_loop", forever),
        patch.object(ws_router, "_ws_receiver", receiver),
        patch.object(ws_router, "_log_stream_listener", listener),
    ):
        await ws_router.websocket_endpoint(ws)

    assert disconnected.is_set() and len(started) == tails
