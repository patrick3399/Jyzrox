"""Characterization of the interactive worker's ``startup()``.

Pins the order of side effects, the Redis keys a boot deletes and the ones that
must survive it, and which step failures abort the boot or are only logged.
"""

import fnmatch
import importlib
import logging
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _steps_module():
    """The module whose globals the startup steps resolve."""
    return importlib.import_module("worker.startup")


DOOMED_KEYS = [
    "download:sem:ehentai",
    "download:sem:gallery_dl:example.com",
    "rescan:progress",
    "rescan:cancel",
    "dedup:progress:status",
    "dedup:progress:signal",
    "dedup:progress:current",
    "dedup:progress:total",
    "dedup:progress:tier",
    "dedup:progress:mode",
    "download:cancel:job-a",
    "download:pid:job-a",
    "pixiv:collection:lock:7:1",
    "subscription:check_lock:3",
]

SURVIVING_KEYS = [
    "download:pause:job-paused",
    "download:pause:job-other",
    "setting:recovery_running",
    "setting:recovery_paused",
    "watcher:enabled",
]


class FakeRedis:
    def __init__(self, trace, data):
        self.trace = trace
        self.data = dict(data)
        self.deleted: set[str] = set()

    async def llen(self, key):
        self.trace.append(f"redis.llen {key}")
        return 0

    async def get(self, key):
        self.trace.append(f"redis.get {key}")
        return self.data.get(key)

    async def set(self, key, value, **_kwargs):
        self.trace.append(f"redis.set {key}={value}")
        self.data[key] = value

    async def delete(self, *keys):
        self.trace.append("redis.delete " + " ".join(keys))
        for key in keys:
            if self.data.pop(key, None) is not None:
                self.deleted.add(key)

    async def scan_iter(self, match):
        self.trace.append(f"redis.scan {match}")
        for key in [k for k in self.data if fnmatch.fnmatchcase(k, match)]:
            yield key


class FakeSession:
    """Answers each startup query by the table and status filter it names."""

    def __init__(self, trace, jobs):
        self.trace = trace
        self.jobs = jobs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt):
        sql = str(stmt)
        verb = sql.split()[0].lower()
        params = stmt.compile().params
        rows = []
        if verb == "update":
            table = sql.split()[1]
        else:
            table = sql.split("FROM", 1)[1].split()[0]
        label = f"db.{verb} {table}"
        if table == "download_jobs":
            status = params["status_1"]
            label += f" {status}"
            rows = self.jobs.get(status, [])
        self.trace.append(label)
        result = MagicMock()
        result.scalars.return_value.all.return_value = rows
        result.all.return_value = [(5, 2)] if table == "images" else []
        return result

    async def commit(self):
        self.trace.append("db.commit")


def _job(job_id, status, gallery_id=None):
    return SimpleNamespace(
        id=job_id,
        status=status,
        gallery_id=gallery_id,
        retry_count=0,
        error=None,
        finished_at=None,
        stop_requested_at=None,
        admission_token="dead",
        subscription_id=None,
    )


def _default_jobs():
    running = _job("job-running", "running", gallery_id=5)
    return {
        "running": [running],
        # Postgres also returns the just-recovered row from the queued query.
        "queued": [running, _job("job-queued", "queued")],
        "paused": [_job("job-paused", "paused")],
    }


@contextmanager
def _boot(*, failures=None, data=None, jobs=None, orphan_configs=(), monitor_enabled=True):
    """Patch every side effect of ``startup()`` and record them in call order."""
    from core.config import settings

    failures = dict(failures or {})
    trace: list[str] = []
    if data is None:
        data = {key: "1" for key in DOOMED_KEYS} | {key: b"1" for key in SURVIVING_KEYS}
        data["setting:recovery_running"] = b"auto_retry"
        data["setting:recovery_paused"] = b"keep_paused"
    redis = FakeRedis(trace, data)
    jobs = _default_jobs() if jobs is None else jobs
    state = SimpleNamespace(trace=trace, redis=redis, jobs=jobs, emitted=[], paths=["/lib"])
    steps = _steps_module()

    def hit(name, result=None):
        trace.append(name)
        if name in failures:
            raise failures[name]
        return result

    def sync(name, result=None):
        return MagicMock(side_effect=lambda *a, **k: hit(name, result))

    def coro(name, result=None):
        async def _call(*_args, **_kwargs):
            return hit(name, result)

        return AsyncMock(side_effect=_call)

    def background(awaitable):
        trace.append(f"background {awaitable.__qualname__.split('.')[-1]}")
        awaitable.close()
        return MagicMock()

    def named_coroutine(name):
        async def _run(*_args, **_kwargs):
            return None

        _run.__qualname__ = name
        return _run

    async def enqueue_download(job, key):
        hit(f"enqueue_download {job.id}")

    async def emit(event, **kwargs):
        hit("emit")
        state.emitted.append((event, kwargs))

    admission = MagicMock()
    admission.return_value.recover_stale_tokens = coro("recover_stale_tokens", 1)
    watcher = MagicMock()
    watcher.start = sync("watcher.start")
    watcher.is_running = True

    patches = [
        patch.object(settings, "library_monitor_enabled", monitor_enabled),
        patch("core.schema_guard.assert_db_at_head", coro("assert_db_at_head")),
        patch("core.redis_client.init_redis", coro("init_redis")),
        patch("core.redis_client.get_redis", return_value=redis),
        patch("core.activity.recorder.start", sync("recorder.start")),
        patch("core.telemetry.sink.start", sync("telemetry.start")),
        patch.object(steps, "detect_unclean_exit", coro("detect_unclean_exit")),
        patch.object(steps, "start_run_marker", coro("start_run_marker")),
        patch("core.logging_setup.install_trace_handler", sync("install_trace_handler")),
        patch("core.log_handler.apply_log_level_from_redis", coro("apply_log_level")),
        patch("plugins.init_plugins", coro("init_plugins")),
        patch("core.site_config.site_config_service.start_listener", coro("site_config.start_listener")),
        patch("core.adaptive.adaptive_engine.load_all_from_db", coro("adaptive.load_all_from_db", 0)),
        patch.object(steps, "ensure_venv", coro("ensure_venv")),
        patch.object(steps, "image_sync_loop", named_coroutine("image_sync_loop")),
        patch("worker.egress_check.run_startup_checks", named_coroutine("run_startup_checks")),
        patch.object(steps, "_ensure_archive_table_schema", coro("ensure_archive_table_schema")),
        patch.object(steps, "_log_level_subscriber", named_coroutine("_log_level_subscriber")),
        patch("asyncio.ensure_future", side_effect=background),
        patch("core.database.AsyncSessionLocal", lambda: FakeSession(trace, jobs)),
        patch.object(steps, "enqueue_download_job", enqueue_download),
        patch("services.download_admission.DownloadAdmission", admission),
        patch.object(steps, "_sweep_orphan_repair_archives", coro("sweep_repair_archives", 1)),
        patch.object(steps, "_settle_orphan_downloading_galleries", coro("settle_downloading_galleries", 1)),
        patch("worker.import_recovery.requeue_orphaned_imports", coro("requeue_orphaned_imports", {"requeued": 2})),
        patch("core.events.emit_safe", emit),
        patch("glob.glob", sync("glob", list(orphan_configs))),
        patch("os.remove", MagicMock(side_effect=lambda p: hit(f"os.remove {p}"))),
        patch("worker._watcher", watcher),
        patch.object(steps, "get_monitored_library_paths", coro("get_monitored_library_paths", state.paths)),
        patch("core.queue.enqueue", AsyncMock(side_effect=lambda name, **kw: hit(f"enqueue {name}"))),
    ]
    for p in patches:
        p.start()
    try:
        yield state
    finally:
        for p in reversed(patches):
            p.stop()


async def _run(ctx=None):
    from worker import startup

    ctx = {} if ctx is None else ctx
    await startup(ctx)
    return ctx


FULL_TRACE = [
    "assert_db_at_head",
    "init_redis",
    "recorder.start",
    "telemetry.start",
    "detect_unclean_exit",
    "start_run_marker",
    "redis.llen saq:default:queued",
    "install_trace_handler",
    "apply_log_level",
    "init_plugins",
    "site_config.start_listener",
    "adaptive.load_all_from_db",
    "ensure_venv",
    "background image_sync_loop",
    "background run_startup_checks",
    "ensure_archive_table_schema",
    "background _log_level_subscriber",
    "redis.scan download:sem:*",
    "redis.delete download:sem:ehentai download:sem:gallery_dl:example.com",
    "redis.delete rescan:progress rescan:cancel dedup:progress:status dedup:progress:signal "
    "dedup:progress:current dedup:progress:total dedup:progress:tier dedup:progress:mode",
    "redis.scan download:cancel:*",
    "redis.delete download:cancel:job-a",
    "redis.scan download:pid:*",
    "redis.delete download:pid:job-a",
    "redis.scan pixiv:collection:lock:*",
    "redis.delete pixiv:collection:lock:7:1",
    "redis.scan subscription:check_lock:*",
    "redis.delete subscription:check_lock:3",
    "redis.get setting:recovery_running",
    "redis.get setting:recovery_paused",
    # running
    "db.select download_jobs running",
    "db.select images",
    "db.update galleries",
    "db.commit",
    "enqueue_download job-running",
    "db.commit",
    # queued
    "db.select download_jobs queued",
    "enqueue_download job-queued",
    "db.commit",
    # paused
    "db.select download_jobs paused",
    "db.select subscriptions",
    "enqueue_download job-paused",
    "db.commit",
    # groups
    "db.update subscription_groups",
    "db.commit",
    "recover_stale_tokens",
    "sweep_repair_archives",
    "settle_downloading_galleries",
    "requeue_orphaned_imports",
    "emit",
    "glob",
    "redis.get watcher:enabled",
    "get_monitored_library_paths",
    "watcher.start",
    'redis.set watcher:status={"running": true, "paths": ["/lib"]}',
    "enqueue ehtag_sync_job",
    "enqueue disk_monitor_job",
]

FULL_LOG = [
    "SAQ Worker started — Jyzrox",
    "SiteConfigService listener started",
    "Fixed 1 orphaned downloading galleries",
    "Re-enqueued recovered running job job-running (retry=1)",
    "Recovered 1 stale running jobs from previous worker session",
    "Re-enqueued stale queued job job-queued",
    "Processed 1 stale queued jobs",
    "Re-enqueued paused job job-paused (pause gate will catch it)",
    "Processed 1 paused jobs from previous session (strategy=keep_paused)",
    "Reset stuck subscription groups to idle",
    "Cleared 1 stale download admission token(s)",
    "Cleared 1 orphaned repair archive table(s)",
    "Settled 1 gallery(ies) stuck on downloading",
]


@pytest.fixture
def worker_log():
    """Records of the ``worker`` logger, taken at the logger itself.

    Not ``caplog``: once any test has run ``configure_logging()``, pytest's capture
    handlers can carry its stdout level filter, which drops INFO.
    """
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append
    logger = logging.getLogger("worker")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    yield records
    logger.removeHandler(handler)
    logger.setLevel(level)


def _messages(records):
    return [r.getMessage() for r in records]


async def test_startup_runs_every_side_effect_in_the_pinned_order(worker_log):
    from core.events import EventType

    with _boot() as state:
        ctx = await _run()

    assert state.trace == FULL_TRACE
    assert _messages(worker_log) == FULL_LOG
    assert ctx["redis"] is state.redis
    assert set(ctx) == {"redis", "_gdl_image_sync_task", "_egress_check_task", "_log_level_task"}
    ((event, payload),) = state.emitted
    assert event == EventType.SYSTEM_WORKER_RECOVERED
    assert list(payload.items()) == [
        ("resource_type", "system"),
        ("running_strategy", "auto_retry"),
        ("paused_strategy", "keep_paused"),
        ("running_retried", 1),
        ("running_failed", 0),
        ("paused_kept", 1),
        ("paused_retried", 0),
        ("paused_failed", 0),
        ("queued_requeued", 1),
        ("stop_finalized", 0),
        ("imports_requeued", 2),
    ]


async def test_startup_deletes_stale_keys_and_keeps_pause_flags():
    with _boot() as state:
        await _run()

    assert state.redis.deleted == set(DOOMED_KEYS)
    assert set(SURVIVING_KEYS) <= set(state.redis.data)


@pytest.mark.parametrize(
    "failing",
    [
        "assert_db_at_head",
        "init_redis",
        "recorder.start",
        "telemetry.start",
        "detect_unclean_exit",
        "start_run_marker",
        "install_trace_handler",
        "apply_log_level",
        "init_plugins",
        "site_config.start_listener",
        "adaptive.load_all_from_db",
        "emit",
        "glob",
        "get_monitored_library_paths",
        "watcher.start",
        "enqueue ehtag_sync_job",
        "enqueue disk_monitor_job",
    ],
)
async def test_startup_step_failure_aborts_the_boot_at_that_point(failing):
    with _boot(failures={failing: RuntimeError("boom")}) as state:
        with pytest.raises(RuntimeError, match="boom"):
            await _run()

    assert state.trace == FULL_TRACE[: FULL_TRACE.index(failing) + 1]


@pytest.mark.parametrize(
    ("failing", "level", "message"),
    [
        ("ensure_venv", logging.ERROR, "gallery-dl venv initialization failed: boom"),
        ("ensure_archive_table_schema", logging.WARNING, "Archive table schema check failed (non-fatal): boom"),
        ("recover_stale_tokens", logging.ERROR, "Failed to clear stale download admission tokens: boom"),
        ("sweep_repair_archives", logging.ERROR, "Failed to sweep orphaned repair archive tables: boom"),
        ("settle_downloading_galleries", logging.ERROR, "Failed to settle galleries stuck on downloading: boom"),
        ("requeue_orphaned_imports", logging.ERROR, "Failed to requeue orphaned local imports: boom"),
    ],
)
async def test_startup_tolerated_step_failure_is_logged_and_the_boot_completes(worker_log, failing, level, message):
    with _boot(failures={failing: RuntimeError("boom")}) as state:
        await _run()

    assert state.trace == FULL_TRACE
    assert (level, message) in [(r.levelno, r.getMessage()) for r in worker_log]
    ((_, payload),) = state.emitted
    assert payload["imports_requeued"] == (0 if failing == "requeue_orphaned_imports" else 2)


@pytest.mark.parametrize("table", ["download_jobs running", "download_jobs queued", "subscription_groups"])
async def test_startup_database_failure_in_recovery_aborts_the_boot(table):
    original = FakeSession.execute

    async def execute(self, stmt):
        result = await original(self, stmt)
        if self.trace[-1].endswith(table):
            raise RuntimeError("db down")
        return result

    with _boot() as state, patch.object(FakeSession, "execute", execute):
        with pytest.raises(RuntimeError, match="db down"):
            await _run()

    assert state.trace[-1].endswith(table)
    assert "recover_stale_tokens" not in state.trace


async def test_startup_enqueue_failures_keep_each_job_in_its_durable_state():
    jobs = _default_jobs()
    failures = {f"enqueue_download job-{s}": RuntimeError("queue down") for s in ("running", "queued", "paused")}
    with _boot(failures=failures, jobs=jobs) as state:
        await _run()

    running, queued = jobs["queued"]
    (paused,) = jobs["paused"]
    assert (running.status, running.error) == ("queued", "Startup redelivery pending: queue down")
    assert (queued.status, queued.error) == ("queued", "Startup redelivery pending: queue down")
    assert (paused.status, paused.error) == ("paused", None)
    # Not re-delivered, so the stale-queued pass picks the running row up again.
    assert state.trace.count("enqueue_download job-running") == 2
    ((_, payload),) = state.emitted
    assert (payload["running_retried"], payload["queued_requeued"], payload["paused_kept"]) == (0, 0, 0)


async def test_startup_paused_auto_retry_enqueue_failure_fails_the_job():
    jobs = {"paused": [_job("job-paused", "paused")]}
    failures = {"enqueue_download job-paused": RuntimeError("queue down")}
    data = {"setting:recovery_paused": b"auto_retry", "download:pause:job-paused": b"1"}
    with _boot(failures=failures, jobs=jobs, data=data) as state:
        await _run()

    (paused,) = jobs["paused"]
    assert (paused.status, paused.error) == ("failed", "Re-enqueue failed on startup: queue down")
    assert "download:pause:job-paused" not in state.redis.data


async def test_startup_unknown_recovery_strategies_fall_back_to_the_defaults():
    data = {"setting:recovery_running": b"nonsense", "setting:recovery_paused": b"nonsense"}
    with _boot(data=data, jobs={}) as state:
        await _run()

    ((_, payload),) = state.emitted
    assert (payload["running_strategy"], payload["paused_strategy"]) == ("auto_retry", "keep_paused")
    # Phases with no rows do not commit; only the subscription group reset does.
    assert state.trace.count("db.commit") == 1


async def test_startup_removes_orphan_configs_and_ignores_unremovable_ones(worker_log):
    configs = ["/app/config/gallery-dl-a.json", "/app/config/gallery-dl-b.json"]
    with _boot(orphan_configs=configs, failures={f"os.remove {configs[0]}": OSError("busy")}) as state:
        await _run()

    assert [t for t in state.trace if t.startswith("os.remove")] == [f"os.remove {c}" for c in configs]
    assert "Cleaned up 2 orphaned gallery-dl config files" in _messages(worker_log)


@pytest.mark.parametrize(
    ("override", "config", "starts"),
    [(None, True, True), (None, False, False), (b"0", True, False), (b"1", False, True)],
)
async def test_startup_watcher_follows_the_override_then_the_config(override, config, starts):
    data = {} if override is None else {"watcher:enabled": override}
    with _boot(data=data, jobs={}, monitor_enabled=config) as state:
        await _run()

    assert ("watcher.start" in state.trace) is starts
    if override is None:
        assert state.redis.data["watcher:enabled"] == ("1" if config else "0")
    else:
        assert state.redis.data["watcher:enabled"] == override
