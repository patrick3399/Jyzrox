"""
Unit tests for the M7 worker startup recovery logic.

Tests cover:
  - mark_failed strategy: running jobs are marked failed instead of re-enqueued
  - auto_retry strategy on paused jobs: pause key deleted, job re-enqueued with
    incremented retry_count
  - SYSTEM_WORKER_RECOVERED event is emitted with the correct recovery counts
"""

import importlib
import os
import sys
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

# Ensure backend directory is on the path
_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if os.path.abspath(_backend_dir) not in sys.path:
    sys.path.insert(0, os.path.abspath(_backend_dir))

# The package attribute ``worker.startup`` is the function, so patch the module object.
startup_steps = importlib.import_module("worker.startup")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _async_iter(items):
    """Yield items as an async iterator (mimics Redis scan_iter)."""
    for item in items:
        yield item


def _make_redis(strategy_running: str | None = None, strategy_paused: str | None = None):
    """Return an AsyncMock Redis with optional recovery strategy pre-seeded."""
    redis = AsyncMock()
    redis.enqueue_job = AsyncMock()
    redis.delete = AsyncMock()
    redis.scan_iter = MagicMock(return_value=_async_iter([]))
    redis.lpush = AsyncMock()
    redis.lrange = AsyncMock(return_value=[])
    redis.ltrim = AsyncMock()
    redis.set = AsyncMock()
    redis.pipeline = MagicMock(return_value=AsyncMock())

    async def _get(key):
        if key == "setting:recovery_running" and strategy_running is not None:
            return strategy_running.encode()
        if key == "setting:recovery_paused" and strategy_paused is not None:
            return strategy_paused.encode()
        return None

    redis.get = AsyncMock(side_effect=_get)
    return redis


def _make_job(
    job_id: str = "job-1",
    status: str = "running",
    url: str = "https://example.com/gallery/1",
    retry_count: int = 0,
    gallery_id: int | None = None,
):
    """Return a MagicMock DownloadJob with the given attributes."""
    job = MagicMock()
    job.id = job_id
    job.status = status
    job.url = url
    job.retry_count = retry_count
    job.gallery_id = gallery_id
    job.max_retries = 3
    job.error = None
    job.finished_at = None
    return job


def _make_session(running_jobs=None, queued_jobs=None, paused_jobs=None):
    """Return an AsyncMock DB session that returns the given job lists.

    Query order in startup():
      1: select running jobs
      2: image count batch + gallery update (only when running_jobs non-empty
         with gallery_ids — up to 2 extra queries)
      N-2: select queued jobs
      N-1: select paused jobs
      N:   update subscription groups
    """
    running_jobs = running_jobs or []
    queued_jobs = queued_jobs or []
    paused_jobs = paused_jobs or []

    # Build the sequence of responses based on whether running_jobs exist
    # and whether they have gallery_ids (which triggers the stuck-fix queries).
    responses = []

    # 1: select running jobs
    responses.append(("scalars", running_jobs))

    if running_jobs:
        gallery_ids = [j.gallery_id for j in running_jobs if j.gallery_id is not None]
        if gallery_ids:
            # image count batch query (returns raw rows, not scalars)
            responses.append(("rows", []))
            # gallery update — returns a result (no scalars needed)
            responses.append(("empty", []))

    # select queued jobs
    responses.append(("scalars", queued_jobs))
    # select paused jobs
    responses.append(("scalars", paused_jobs))
    # subscription group reset (UPDATE)
    responses.append(("empty", []))

    session = AsyncMock()
    session.commit = AsyncMock()
    session.flush = AsyncMock()

    call_idx = [0]

    async def _execute(stmt, *_args, **_kwargs):
        result = MagicMock()
        scalars = MagicMock()

        idx = call_idx[0]
        call_idx[0] += 1

        if idx < len(responses):
            resp_type, data = responses[idx]
        else:
            resp_type, data = "empty", []

        if resp_type == "scalars":
            scalars.all.return_value = data
        elif resp_type == "rows":
            result.all.return_value = data
            scalars.all.return_value = []
        else:
            scalars.all.return_value = []
            result.all.return_value = []

        result.scalars.return_value = scalars
        return result

    session.execute = AsyncMock(side_effect=_execute)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session


@contextmanager
def _startup_patches(redis_mock, session, mock_enqueue=None, mock_emit=None):
    """Context manager that patches all startup() side-effects.

    The activity recorder and trace sink are process-wide singletons: a real
    start leaves a task on this test's event loop. They are patched out here
    because ``_side_effect_patches`` is at the compiler's limit of nested blocks.
    """
    with patch("core.activity.recorder.start"), patch("core.telemetry.sink.start"):
        with _side_effect_patches(redis_mock, session, mock_enqueue, mock_emit) as mocks:
            yield mocks


@contextmanager
def _side_effect_patches(redis_mock, session, mock_enqueue, mock_emit):
    """redis_mock is what get_redis() returns; it carries the strategy settings."""
    if mock_enqueue is None:
        mock_enqueue = AsyncMock()
    if mock_emit is None:
        mock_emit = AsyncMock()

    mock_adaptive = MagicMock()
    mock_adaptive.load_all_from_db = AsyncMock(return_value=0)

    mock_site_config = MagicMock()
    mock_site_config.start_listener = AsyncMock()

    def _discard_background_task(coro):
        coro.close()
        return MagicMock()

    with (
        # startup() first asserts the DB is at the schema head via asyncpg; the
        # test DB is SQLite, so bypass the guard (its own tests cover it).
        patch("core.schema_guard.assert_db_at_head", new_callable=AsyncMock),
        patch("core.redis_client.init_redis", new_callable=AsyncMock),
        patch("core.redis_client.get_redis", return_value=redis_mock),
        patch("core.logging_setup.install_trace_handler"),
        patch("core.log_handler.apply_log_level_from_redis", new_callable=AsyncMock),
        patch("plugins.init_plugins", new_callable=AsyncMock),
        patch("core.site_config.site_config_service", mock_site_config),
        patch("core.adaptive.adaptive_engine", mock_adaptive),
        patch.object(startup_steps, "ensure_venv", new_callable=AsyncMock),
        patch.object(startup_steps, "_ensure_archive_table_schema", new_callable=AsyncMock),
        patch("core.database.AsyncSessionLocal", return_value=session),
        patch.object(startup_steps, "enqueue_download_job", mock_enqueue),
        patch.object(
            startup_steps, "compute_job_key", side_effect=lambda jid, rc: f"retry:{jid}:{rc}" if rc > 0 else str(jid)
        ),
        patch("core.events.emit_safe", mock_emit),
        patch("worker._watcher") as mock_watcher,
        patch("worker.asyncio.ensure_future", side_effect=_discard_background_task),
        patch("worker.asyncio.get_running_loop", return_value=MagicMock()),
        patch.object(startup_steps, "get_monitored_library_paths", new_callable=AsyncMock, return_value=[]),
        patch("glob.glob", return_value=[]),
        patch("core.queue.enqueue", new_callable=AsyncMock),
    ):
        mock_watcher.start = MagicMock()
        mock_watcher.is_running = False
        yield {"enqueue": mock_enqueue, "emit": mock_emit}


async def _run_startup(redis, session, mock_enqueue=None, mock_emit=None):
    """Run worker.startup() with all side-effects patched."""
    with _startup_patches(redis, session, mock_enqueue, mock_emit) as mocks:
        from worker import startup

        mock_worker = MagicMock()
        mock_worker.queue = AsyncMock()
        await startup({"redis": redis, "worker": mock_worker})
    return mocks


# ---------------------------------------------------------------------------
# Running-job recovery: mark_failed strategy
# ---------------------------------------------------------------------------


class TestStartupBackgroundChecks:
    async def test_startup_schedules_egress_self_check_without_awaiting_it(self):
        """The IPv6 / Happy Eyeballs self-check runs in the background, never blocking startup."""
        redis = _make_redis(strategy_running="keep_paused", strategy_paused="keep_paused")
        session = _make_session(running_jobs=[])
        scheduled = []

        def _record(coro):
            scheduled.append(coro.__qualname__)
            coro.close()
            return MagicMock()

        with _startup_patches(redis, session), patch("worker.asyncio.ensure_future", side_effect=_record):
            from worker import startup

            mock_worker = MagicMock()
            mock_worker.queue = AsyncMock()
            await startup({"redis": redis, "worker": mock_worker})

        assert "run_startup_checks" in scheduled


class TestStartupMarkFailedStrategy:
    """When setting:recovery_running = mark_failed, running jobs are failed."""

    async def test_startup_mark_failed_strategy_sets_job_status_to_failed(self):
        """Running jobs must be marked as failed when running_strategy=mark_failed."""
        job = _make_job("job-abc", status="running")
        redis = _make_redis(strategy_running="mark_failed", strategy_paused="keep_paused")
        session = _make_session(running_jobs=[job])

        mock_enqueue = AsyncMock()
        await _run_startup(redis, session, mock_enqueue=mock_enqueue)

        assert job.status == "failed"
        assert job.error == "Marked failed by recovery policy"
        assert job.finished_at is not None
        mock_enqueue.assert_not_awaited()

    async def test_startup_clears_crashed_execution_token_before_recovery(self):
        """A process-local token cannot survive worker death and block capacity forever."""
        job = _make_job("job-token", status="running")
        job.admission_token = "dead-worker-token"
        redis = _make_redis(strategy_running="auto_retry", strategy_paused="keep_paused")
        session = _make_session(running_jobs=[job])

        await _run_startup(redis, session)

        assert job.admission_token is None
        assert job.status == "queued"

    async def test_startup_mark_failed_strategy_emits_correct_counts(self):
        """mark_failed strategy: running_failed count is correct in emitted event."""
        jobs = [_make_job(f"job-{i}", status="running") for i in range(3)]
        redis = _make_redis(strategy_running="mark_failed", strategy_paused="keep_paused")
        session = _make_session(running_jobs=jobs)

        mock_emit = AsyncMock()
        await _run_startup(redis, session, mock_emit=mock_emit)

        mock_emit.assert_awaited_once()
        _, kwargs = mock_emit.call_args
        assert kwargs.get("running_failed") == 3
        assert kwargs.get("running_retried") == 0


# ---------------------------------------------------------------------------
# Paused-job recovery: auto_retry strategy
# ---------------------------------------------------------------------------


class TestStartupPausedAutoRetry:
    """When setting:recovery_paused = auto_retry, paused jobs are re-enqueued."""

    async def test_startup_paused_auto_retry_deletes_pause_key_and_reenqueues(self):
        """auto_retry on paused jobs: pause key deleted, job re-enqueued as queued."""
        job = _make_job("job-p1", status="paused", retry_count=0)
        redis = _make_redis(strategy_running="auto_retry", strategy_paused="auto_retry")
        session = _make_session(paused_jobs=[job])

        mock_enqueue = AsyncMock()
        await _run_startup(redis, session, mock_enqueue=mock_enqueue)

        redis.delete.assert_any_call("download:pause:job-p1")
        assert job.status == "queued"
        assert job.retry_count == 1
        assert job.error is None
        mock_enqueue.assert_awaited()

    async def test_startup_paused_auto_retry_emits_correct_counts(self):
        """auto_retry strategy: paused_retried count is correct in emitted event."""
        jobs = [_make_job(f"job-p{i}", status="paused", retry_count=0) for i in range(2)]
        redis = _make_redis(strategy_running="auto_retry", strategy_paused="auto_retry")
        session = _make_session(paused_jobs=jobs)

        mock_emit = AsyncMock()
        await _run_startup(redis, session, mock_emit=mock_emit)

        mock_emit.assert_awaited_once()
        _, kwargs = mock_emit.call_args
        assert kwargs.get("paused_retried") == 2
        assert kwargs.get("paused_kept") == 0


# ---------------------------------------------------------------------------
# Event emission: SYSTEM_WORKER_RECOVERED
# ---------------------------------------------------------------------------


class TestStartupEmitsWorkerRecoveredEvent:
    """startup() must emit SYSTEM_WORKER_RECOVERED with correct recovery counts."""

    async def test_startup_emits_worker_recovered_event_with_correct_counts(self):
        """After recovery, emit_safe is called with SYSTEM_WORKER_RECOVERED and counts."""
        from core.events import EventType

        running_job = _make_job("job-r1", status="running")
        paused_job = _make_job("job-p1", status="paused")
        redis = _make_redis(strategy_running="auto_retry", strategy_paused="keep_paused")
        session = _make_session(running_jobs=[running_job], paused_jobs=[paused_job])

        mock_emit = AsyncMock()
        await _run_startup(redis, session, mock_emit=mock_emit)

        mock_emit.assert_awaited_once()
        args, kwargs = mock_emit.call_args
        assert args[0] == EventType.SYSTEM_WORKER_RECOVERED
        assert kwargs.get("resource_type") == "system"
        assert kwargs.get("running_retried") == 1
        assert kwargs.get("running_failed") == 0
        assert kwargs.get("paused_kept") == 1
        assert kwargs.get("paused_retried") == 0

    async def test_startup_emits_worker_recovered_event_includes_strategy_fields(self):
        """SYSTEM_WORKER_RECOVERED event includes running_strategy and paused_strategy."""
        redis = _make_redis(strategy_running="mark_failed", strategy_paused="mark_failed")
        session = _make_session()

        mock_emit = AsyncMock()
        await _run_startup(redis, session, mock_emit=mock_emit)

        mock_emit.assert_awaited_once()
        _, kwargs = mock_emit.call_args
        assert kwargs.get("running_strategy") == "mark_failed"
        assert kwargs.get("paused_strategy") == "mark_failed"

    async def test_startup_no_stale_jobs_still_emits_recovered_event(self):
        """emit_safe is called even when there are no stale jobs to recover."""
        from core.events import EventType

        redis = _make_redis()
        session = _make_session()

        mock_emit = AsyncMock()
        await _run_startup(redis, session, mock_emit=mock_emit)

        mock_emit.assert_awaited_once()
        args, _ = mock_emit.call_args
        assert args[0] == EventType.SYSTEM_WORKER_RECOVERED


# ---------------------------------------------------------------------------
# Running → queued recovery must deliver each job once
# ---------------------------------------------------------------------------


class TestStartupRecoveredJobSingleDelivery:
    """A recovered running job is committed as queued before the stale-queued
    pass reads queued rows, so that pass sees it again."""

    async def test_startup_recovered_running_job_is_not_enqueued_again_as_stale_queued(self):
        """Two deliveries of one Pixiv author sync: the loser of the author lock
        marked the shared row failed while the winner kept downloading."""
        job = _make_job("job-rec", status="running")
        redis = _make_redis(strategy_running="auto_retry", strategy_paused="keep_paused")
        # Postgres returns the just-recovered row from the queued query too.
        session = _make_session(running_jobs=[job], queued_jobs=[job])

        mock_enqueue = AsyncMock()
        mock_emit = AsyncMock()
        await _run_startup(redis, session, mock_enqueue=mock_enqueue, mock_emit=mock_emit)

        assert mock_enqueue.await_count == 1
        assert mock_enqueue.await_args.args[1] == "retry:job-rec:1"
        _, kwargs = mock_emit.call_args
        assert kwargs.get("running_retried") == 1
        assert kwargs.get("queued_requeued") == 0

    async def test_startup_still_redelivers_a_genuinely_stale_queued_job(self):
        recovered = _make_job("job-rec", status="running")
        stale = _make_job("job-stale", status="queued")
        redis = _make_redis(strategy_running="auto_retry", strategy_paused="keep_paused")
        session = _make_session(running_jobs=[recovered], queued_jobs=[recovered, stale])

        mock_enqueue = AsyncMock()
        await _run_startup(redis, session, mock_enqueue=mock_enqueue)

        delivered = [call.args[0].id for call in mock_enqueue.await_args_list]
        assert delivered == ["job-rec", "job-stale"]

    async def test_startup_clears_pixiv_author_locks_left_by_a_killed_sync(self):
        """A hard reboot leaves the lock behind with the job's own id; the
        recovered delivery of that job would fail on it until the TTL expires."""
        redis = _make_redis()
        lock = b"pixiv:collection:lock:7:4270386"

        def _scan(match=None, **_kwargs):
            return _async_iter([lock] if match == "pixiv:collection:lock:*" else [])

        redis.scan_iter = MagicMock(side_effect=_scan)
        session = _make_session()

        await _run_startup(redis, session)

        redis.delete.assert_any_call(lock)
