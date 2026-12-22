"""Activity recorder: never blocks callers, batches inserts (ADR 0031)."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core import activity
from core.activity import ActivityEntry, ActivityRecorder, _details_json


async def test_recorder_writes_queued_entries_in_one_batch():
    rec = ActivityRecorder()
    for i in range(3):
        rec.record(ActivityEntry(action=f"a{i}"))
    with patch("core.activity._write_batch", AsyncMock()) as write:
        await rec.flush()
    write.assert_awaited_once()
    assert [e.action for e in write.await_args.args[0]] == ["a0", "a1", "a2"]


async def test_recorder_drops_instead_of_blocking_when_the_queue_is_full():
    rec = ActivityRecorder(max_queue=2)
    for i in range(5):
        rec.record(ActivityEntry(action=f"a{i}"))
    assert rec.dropped == 3


async def test_recorder_logs_and_survives_a_database_failure(caplog):
    rec = ActivityRecorder()
    rec.record(ActivityEntry(action="a"))
    caplog.set_level(logging.WARNING, logger="core.activity")
    with patch("core.activity._write_batch", AsyncMock(side_effect=RuntimeError("db down"))):
        await rec.flush()
    assert "dropped 1 activity entries" in caplog.text
    assert rec.dropped == 1


async def test_recorder_retries_rows_one_by_one_so_one_bad_row_does_not_drop_the_batch():
    written: list[str] = []

    async def write(batch):
        if any(e.action == "bad" for e in batch):
            raise RuntimeError("foreign key violation")
        written.extend(e.action for e in batch)

    rec = ActivityRecorder()
    for action in ("a", "bad", "c"):
        rec.record(ActivityEntry(action=action))
    with (
        patch("core.activity._write_batch", write),
        patch("core.activity._database_reachable", AsyncMock(return_value=True)),
    ):
        await rec.flush()

    assert written == ["a", "c"]
    assert rec.dropped == 1


async def test_recorder_does_not_retry_row_by_row_when_the_database_is_unreachable():
    write = AsyncMock(side_effect=OSError("connection refused"))
    rec = ActivityRecorder()
    for i in range(3):
        rec.record(ActivityEntry(action=f"a{i}"))
    with (
        patch("core.activity._write_batch", write),
        patch("core.activity._database_reachable", AsyncMock(return_value=False)),
    ):
        await rec.flush()

    write.assert_awaited_once()
    assert rec.dropped == 3


async def test_recorder_stops_row_by_row_retry_when_the_database_goes_away_midway():
    write = AsyncMock(side_effect=OSError("gone"))
    rec = ActivityRecorder()
    for i in range(10):
        rec.record(ActivityEntry(action=f"a{i}"))
    with (
        patch("core.activity._write_batch", write),
        patch("core.activity._database_reachable", AsyncMock(side_effect=[True, False])),
    ):
        await rec.flush()

    assert write.await_count == 2  # the batch, then one row
    assert rec.dropped == 10


async def test_recorder_stop_flushes_pending_entries():
    rec = ActivityRecorder()
    with patch("core.activity._write_batch", AsyncMock()) as write:
        rec.start()
        rec.record(ActivityEntry(action="late"))
        await rec.stop()
    assert write.await_args.args[0][0].action == "late"


async def test_recorder_stop_does_not_cancel_the_insert_in_flight():
    written: list[str] = []
    inserting = asyncio.Event()

    async def slow_write(batch):
        inserting.set()
        await asyncio.sleep(0.05)
        written.extend(e.action for e in batch)

    rec = ActivityRecorder()
    with patch("core.activity._write_batch", slow_write), patch("core.activity._FLUSH_INTERVAL_S", 0.01):
        rec.start()
        rec.record(ActivityEntry(action="in-flight"))
        await asyncio.wait_for(inserting.wait(), 1)
        rec.record(ActivityEntry(action="queued-behind"))
        await rec.stop()

    assert written == ["in-flight", "queued-behind"]


async def test_recorder_stop_returns_when_the_database_hangs():
    async def hang(_batch):
        await asyncio.sleep(60)

    rec = ActivityRecorder()
    with patch("core.activity._write_batch", hang), patch("core.activity._STOP_TIMEOUT_S", 0.05):
        rec.start()
        rec.record(ActivityEntry(action="a"))
        await asyncio.wait_for(rec.stop(), 1)


def test_details_larger_than_4kb_are_replaced_by_a_truncated_preview():
    raw = _details_json({"blob": "x" * 10_000})
    data = json.loads(raw)
    assert data["truncated"] is True
    assert len(raw.encode()) < 4096


def test_details_of_wide_characters_still_fit_after_truncation():
    raw = _details_json({"blob": "圖" * 10_000})
    assert len(raw.encode()) <= 4096


@pytest.mark.parametrize(
    "details",
    [
        {"error": "proxy http://user:hunter2@10.0.0.1:8080 refused"},
        {"error": "GET https://x.test/api?api_key=hunter2&q=1 failed"},
        {"progress": {"status_text": "https://x.test/f?token=hunter2"}},
        {"progress": {"details": ["Authorization: Bearer hunter2"]}},
        {"error": "Cookie: PHPSESSID=hunter2; igneous=hunter2"},
        {"refresh_token": "hunter2"},
        {"nested": [{"password": "hunter2"}, {"cookies": {"sk": "hunter2"}}]},
    ],
)
def test_details_never_carry_credentials_into_the_database(details):
    raw = _details_json(details)
    assert "hunter2" not in raw
    json.loads(raw)


@pytest.mark.parametrize(
    ("given", "expected"),
    [("10.1.2.3", "10.1.2.3"), ("fe80::1%eth0", "fe80::1"), ("unknown", None), ("", None), (None, None)],
)
async def test_write_batch_sends_null_for_a_client_host_that_is_not_an_ip(given, expected):
    session = MagicMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()

    @asynccontextmanager
    async def factory():
        yield session

    with patch("core.database.async_session", factory):
        await activity._write_batch([ActivityEntry(action="a", ip=given)])

    assert session.execute.await_args.args[1][0]["ip"] == expected


@pytest.mark.parametrize("days", [0, -1])
async def test_prune_activity_zero_or_negative_retention_deletes_nothing(days):
    factory = MagicMock()
    with patch("core.database.async_session", factory), pytest.raises(ValueError):
        await activity.prune_activity(days)
    factory.assert_not_called()
