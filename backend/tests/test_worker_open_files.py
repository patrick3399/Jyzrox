"""The memory monitor also warns before the worker runs out of file descriptors.

At the limit, unrelated jobs fail with "[Errno 24] Too many open files" until the
worker is restarted (2026-10-26, 2026-12-12), and nothing reported it beforehand.
"""

import logging
import os
from unittest.mock import AsyncMock

import pytest

import worker
from worker import open_files


@pytest.fixture
def alerts(monkeypatch):
    push = AsyncMock()
    monkeypatch.setattr("services.cache.push_system_alert", push)
    monkeypatch.setattr("worker.memory.read_container_memory_detail", lambda: None)
    return push


def test_sample_counts_a_newly_opened_descriptor():
    before = open_files.sample()
    fd = os.open(os.devnull, os.O_RDONLY)
    try:
        after = open_files.sample()
    finally:
        os.close(fd)
    assert before is not None and after is not None
    assert after.used == before.used + 1
    assert after.limit > 0


async def test_monitor_alerts_when_open_files_reach_the_threshold(alerts, monkeypatch, caplog):
    monkeypatch.setattr(open_files, "sample", lambda: open_files.OpenFiles(used=717, limit=1024))
    with caplog.at_level(logging.WARNING):
        await worker.memory_monitor_job({})
    alerts.assert_awaited_once()
    assert "717" in caplog.text


async def test_monitor_is_silent_below_the_open_file_threshold(alerts, monkeypatch):
    monkeypatch.setattr(open_files, "sample", lambda: open_files.OpenFiles(used=716, limit=1024))
    await worker.memory_monitor_job({})
    alerts.assert_not_awaited()


async def test_monitor_survives_an_unreadable_descriptor_count(alerts, monkeypatch):
    monkeypatch.setattr(open_files, "sample", lambda: None)
    await worker.memory_monitor_job({})
    alerts.assert_not_awaited()
