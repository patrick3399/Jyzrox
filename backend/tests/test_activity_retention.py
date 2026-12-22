"""Recorder lifecycle and retention of activity rows (ADR 0031)."""

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


async def _run_log_cleanup(mock_redis, days):
    from worker import log_cleanup_job

    with (
        patch("core.redis_client.get_redis", return_value=mock_redis),
        patch("services.settings_store.get_int_setting", AsyncMock(return_value=days)) as setting,
        patch("core.activity.prune_activity", AsyncMock(return_value=12)) as prune,
    ):
        result = await log_cleanup_job({})
    setting.assert_any_await("setting:activity_retention_days", 180)
    return result, prune


async def test_log_cleanup_job_prunes_activity_with_configured_retention(mock_redis):
    result, prune = await _run_log_cleanup(mock_redis, 30)

    prune.assert_awaited_once_with(30)
    assert result["activity_pruned"] == 12


async def test_log_cleanup_job_deletes_the_legacy_redis_log_buffer(mock_redis):
    result, _ = await _run_log_cleanup(mock_redis, 180)

    mock_redis.delete.assert_awaited_once_with("system_logs", "setting:log_max_entries", "setting:log_retention_days")
    mock_redis.lrange.assert_not_called()
    assert result == {"activity_pruned": 12}


@pytest.mark.parametrize("days", [0, -5])
async def test_log_cleanup_job_zero_or_negative_activity_retention_keeps_every_row(mock_redis, days):
    result, prune = await _run_log_cleanup(mock_redis, days)

    prune.assert_not_awaited()
    assert result["activity_pruned"] == 0


async def test_worker_shutdown_stops_the_recorder_before_the_first_redis_call():
    """On a host reboot Redis is already gone and the delete raises, skipping what follows."""
    from worker import shutdown

    redis = AsyncMock()
    redis.delete = AsyncMock(side_effect=ConnectionError("redis is gone"))
    with (
        patch("core.activity.recorder.stop", AsyncMock()) as stop,
        patch("core.telemetry.sink.stop", AsyncMock()) as sink_stop,
        pytest.raises(ConnectionError),
    ):
        await shutdown({"redis": redis})

    stop.assert_awaited_once()
    sink_stop.assert_awaited_once()


async def test_worker_entry_point_flushes_entries_recorded_after_the_recorder_stopped(monkeypatch):
    """Only the interactive worker has a shutdown hook; the other queues may still emit."""
    from core import activity
    from worker import __main__ as entry

    written: list[str] = []

    async def write(batch):
        written.extend(e.action for e in batch)

    async def start():
        activity.record(activity.ActivityEntry(action="late"))

    fake = MagicMock()
    fake.start = start
    monkeypatch.setattr(entry, "build_workers", lambda: [fake])
    monkeypatch.setattr(activity, "recorder", activity.ActivityRecorder())
    monkeypatch.setattr(activity, "_write_batch", write)

    with patch("core.telemetry.sink.stop", AsyncMock()) as sink_stop:
        await entry._main()

    assert written == ["late"]
    sink_stop.assert_awaited_once()


def _real_lifespan():
    """conftest swaps ``main.lifespan`` for a no-op; the patcher still holds the original."""
    conftest = next(m for m in list(sys.modules.values()) if hasattr(m, "_lifespan_patch"))
    return conftest._lifespan_patch.temp_original


async def test_api_lifespan_runs_the_recorder_and_stops_it_before_redis_closes():
    import main

    order: list[str] = []
    recorder = MagicMock()
    recorder.start = MagicMock(side_effect=lambda: order.append("start"))
    recorder.stop = AsyncMock(side_effect=lambda: order.append("stop"))
    sink = MagicMock()
    sink.start = MagicMock()
    sink.stop = AsyncMock(side_effect=lambda: order.append("sink_stop"))

    async def close_redis():
        order.append("close_redis")

    with (
        patch("core.activity.recorder", recorder),
        patch.object(main, "telemetry_sink", sink),
        patch.object(main, "_verify_schema_current", AsyncMock()),
        patch.object(main, "init_redis", AsyncMock()),
        patch.object(main, "close_redis", close_redis),
        patch.object(main, "init_queue", AsyncMock()),
        patch.object(main, "close_queue", AsyncMock()),
        patch.object(main, "engine", AsyncMock()),
        patch.object(main, "install_trace_handler"),
        patch("core.log_handler.apply_log_level_from_redis", AsyncMock(return_value="INFO")),
        patch("plugins.init_plugins", AsyncMock()),
        patch("plugins.registry.plugin_registry.get_browse_routers", return_value=[]),
        patch("core.site_config.site_config_service.start_listener", AsyncMock()),
        patch("core.site_config.site_config_service.stop_listener", AsyncMock()),
        patch("services.memory_watch.memory_watch_loop", AsyncMock()),
        patch("services.eh_client.shutdown_shared_clients", AsyncMock()),
        patch("services.pixiv_client.shutdown_shared_pixiv_clients", AsyncMock()),
    ):
        async with _real_lifespan()(main.app):
            assert order == ["start"]

    assert order == ["start", "stop", "sink_stop", "close_redis"]
