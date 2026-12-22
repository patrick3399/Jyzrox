"""
SAQ Worker entry point.

Run with:  python -m worker
"""

import asyncio
import json
import logging
from datetime import UTC
from pathlib import Path

from saq import CronJob

from core.config import get_monitored_library_paths, settings
from core.logging_setup import configure_logging
from core.redis_client import close_redis
from core.request_context import bind_job_request_id
from core.scheduled_task_catalog import CATALOG
from core.trace_hooks import trace_job_finish, trace_job_start
from core.watcher import LibraryWatcher
from worker.backup import database_backup_job
from worker.dedup_scan import dedup_scan_job
from worker.dedup_tier1 import dedup_tier1_job
from worker.dedup_tier2 import dedup_tier2_job
from worker.dedup_tier3 import dedup_tier3_job
from worker.download import download_job
from worker.download_stop import finalize_stopped_job
from worker.ehtag_sync import ehtag_sync_job
from worker.explorer_stats import explorer_folder_stats_job
from worker.gallery_dl_venv import rollback_job as gdl_rollback_job
from worker.gallery_dl_venv import upgrade_job as gdl_upgrade_job
from worker.helpers import _sha256, env_int
from worker.importer import (
    _build_gallery,
    _extract_tags,
    _normalize_tags,
    batch_import_job,
    import_job,
    local_import_job,
    upsert_metadata_gallery_tags,
)
from worker.link_hash import link_hash_job
from worker.liveness import clear_run_marker
from worker.memory import after_process_hook
from worker.memory_monitor import memory_monitor_job
from worker.novel_index import novel_index_job
from worker.novel_sync import novel_sync_job
from worker.pixiv_collection import pixiv_collection_job
from worker.reconciliation import reconciliation_job
from worker.retry import retry_failed_downloads_job
from worker.scan import (
    auto_discover_job,
    move_library_path_job,
    reconcile_library_path_job,
    rescan_by_path_job,
    rescan_gallery_job,
    rescan_library_job,
    rescan_library_path_job,
    scheduled_scan_job,
)

# Importing the submodule binds it to ``worker.startup``; the function defined below replaces that binding.
from worker.startup import _ensure_archive_table_schema as _ensure_archive_table_schema
from worker.startup import _finish_stop_requested as _finish_stop_requested
from worker.startup import _log_level_subscriber as _log_level_subscriber
from worker.startup import _settle_orphan_downloading_galleries as _settle_orphan_downloading_galleries
from worker.startup import _sweep_orphan_repair_archives as _sweep_orphan_repair_archives
from worker.startup import (
    announce_recovery,
    clear_process_local_keys,
    enqueue_boot_jobs,
    install_logging,
    load_adaptive,
    load_plugins,
    migrate_legacy_queue,
    open_connections,
    prepare_gallery_dl,
    recover_download_jobs,
    release_admission_tokens,
    release_dead_queue_jobs,
    remove_orphan_configs,
    report_previous_run,
    requeue_imports,
    reset_subscription_groups,
    settle_downloading_galleries,
    start_log_level_subscriber,
    start_watcher,
    sweep_repair_archives,
    verify_schema,
)
from worker.startup import clear_subscription_check_locks as clear_subscription_check_locks
from worker.subscription import (
    check_followed_artists,
    check_single_subscription,
)
from worker.subscription_group import (
    check_subscription_group,
    subscription_scheduler,
)
from worker.thumbhash_backfill import thumbhash_backfill_job
from worker.thumbnail import cover_thumbnail_job, thumbnail_job
from worker.trash import trash_gc_job, trash_purge_job

configure_logging()
logger = logging.getLogger("worker")


# ── Lifecycle ────────────────────────────────────────────────────────

_watcher = LibraryWatcher()


# auto_discover_job takes no path — it rescans every library root. The watcher
# debounces per directory, so creating N directories fires N timers that would
# each enqueue the same full-library scan (extracting a 200-folder archive =
# 200 full scans). A stable SAQ key collapses the burst into one pending job.
# Trade-off: a directory appearing while a scan is already running may not be
# picked up by that run, but the file events inside it still schedule their own
# rescan_by_path_job, and the next scan is a full sweep either way.
_AUTO_DISCOVER_JOB_KEY = "watcher-auto-discover"


def _watcher_job_kwargs(job_name: str, args: tuple) -> dict:
    """Translate watchdog's positional callback into durable SAQ kwargs."""
    if job_name == "auto_discover_job" and not args:
        return {"watcher_origin": True, "_job_id": _AUTO_DISCOVER_JOB_KEY}
    if job_name == "rescan_by_path_job" and len(args) == 1:
        return {"dir_path": args[0], "watcher_origin": True}
    if job_name == "move_library_path_job" and len(args) == 4:
        return {
            "old_path": args[0],
            "new_path": args[1],
            "destination_device": args[2],
            "destination_inode": args[3],
            "watcher_origin": True,
        }
    if job_name == "reconcile_library_path_job" and len(args) == 4:
        return {
            "old_paths": args[0],
            "new_path": args[1],
            "destination_device": args[2],
            "destination_inode": args[3],
            "watcher_origin": True,
        }
    raise ValueError(f"Unsupported watcher job callback: {job_name}({len(args)} args)")


async def startup(ctx: dict) -> None:
    """Boot the interactive worker. This list defines the order; the steps are in ``worker.startup``."""
    logger.info("SAQ Worker started — Jyzrox")
    await verify_schema(ctx)
    await open_connections(ctx)
    # Must run before anything repairs state.
    await report_previous_run(ctx)
    # Migrate any jobs left in the legacy 'default' queue (one-time, idempotent)
    await migrate_legacy_queue(ctx)
    await install_logging(ctx)
    await load_plugins(ctx)
    await load_adaptive(ctx)
    # Before job recovery: downloads need the venv.
    await prepare_gallery_dl(ctx)
    await start_log_level_subscriber(ctx)
    await clear_process_local_keys(ctx)
    # Before anything is re-enqueued under a key the dead process still holds.
    await release_dead_queue_jobs(ctx)
    report = await recover_download_jobs(ctx)
    await reset_subscription_groups(ctx)
    await release_admission_tokens(ctx)
    await sweep_repair_archives(ctx)
    await settle_downloading_galleries(ctx)
    report.counts["imports_requeued"] = await requeue_imports(ctx)
    await announce_recovery(ctx, report)
    await remove_orphan_configs(ctx)
    await start_watcher(ctx)
    await enqueue_boot_jobs(ctx)


async def shutdown(ctx: dict) -> None:
    logger.info("SAQ Worker shutting down")
    _watcher.stop()
    gdl_sync_task = ctx.get("_gdl_image_sync_task")
    if gdl_sync_task is not None and not gdl_sync_task.done():
        gdl_sync_task.cancel()
        try:
            await gdl_sync_task
        except asyncio.CancelledError:
            pass
    egress_task = ctx.get("_egress_check_task")
    if egress_task is not None and not egress_task.done():
        egress_task.cancel()
        try:
            await egress_task
        except asyncio.CancelledError:
            pass
    # Cancel log level subscriber
    log_level_task = ctx.get("_log_level_task")
    if log_level_task is not None and not log_level_task.done():
        log_level_task.cancel()
        try:
            await log_level_task
        except asyncio.CancelledError:
            pass
    # Before the first Redis call: on a host reboot Redis is already gone, the
    # delete below raises, and everything after it is skipped.
    from core.activity import recorder

    await recorder.stop()
    from core.telemetry import sink as telemetry_sink

    await telemetry_sink.stop()
    r = ctx.get("redis")
    if r is not None:
        await r.delete("watcher:status")
        # Reaching here means the run ended on its own terms, so the next boot
        # must not report it as a crash.
        await clear_run_marker(r)
    await close_redis()


# ── Toggle Watcher ────────────────────────────────────────────────────


async def _start_library_watcher(r, paths: list[str]) -> None:
    """(Re)start the watcher on ``paths`` and publish whether it actually runs."""
    loop = asyncio.get_running_loop()

    def enqueue_sync(job_name: str, *args):
        import core.queue

        kwargs = _watcher_job_kwargs(job_name, args)
        asyncio.run_coroutine_threadsafe(core.queue.enqueue(job_name, **kwargs), loop)

    _watcher.start(paths, enqueue_sync, settings.watcher_debounce_seconds)
    await r.set("watcher:status", json.dumps({"running": _watcher.is_running, "paths": paths}))


async def toggle_watcher_job(ctx: dict, enabled: bool) -> dict:
    """Start or stop the file system watcher on behalf of the API.

    The API cannot directly touch the watchdog Observer because it lives in the
    worker process.  Instead the API enqueues this job so the worker acts on the
    desired state immediately.

    The ``watcher:enabled`` Redis key (already written by the API before
    enqueuing this job) serves as the durable record that ``startup()`` reads on
    the next worker restart.
    """
    r = ctx["redis"]
    if enabled:
        paths = await get_monitored_library_paths()
        if not paths:
            logger.warning("[toggle_watcher] No library paths configured — cannot start watcher")
            _watcher.stop()
            await r.set("watcher:status", json.dumps({"running": False, "paths": []}))
            return {"status": "no_paths"}

        # The API also enqueues this when a library is added or removed, so
        # "running" alone does not mean the watcher is on the right paths.
        if _watcher.is_running and set(_watcher.watched_paths) == {p for p in paths if Path(p).is_dir()}:
            logger.info("[toggle_watcher] Already running — no-op")
            return {"status": "already_running"}

        await _start_library_watcher(r, paths)
        logger.info("[toggle_watcher] Started, watching %d path(s)", len(paths))
        return {"status": "started", "paths": paths}
    else:
        if not _watcher.is_running:
            logger.info("[toggle_watcher] Already stopped — no-op")
            await r.set("watcher:status", json.dumps({"running": False, "paths": []}))
            return {"status": "already_stopped"}

        _watcher.stop()
        await r.set("watcher:status", json.dumps({"running": False, "paths": []}))
        logger.info("[toggle_watcher] Stopped")
        return {"status": "stopped"}


# ── Rate Limit Schedule ───────────────────────────────────────────────


async def rate_limit_schedule_job(ctx: dict) -> dict:
    """Check the rate limit schedule and update the active flag in Redis."""
    from datetime import datetime, timezone  # noqa: F401

    r = ctx["redis"]

    enabled_val = await r.get("rate_limit:schedule:enabled")
    enabled = enabled_val in (b"1", "1")

    if not enabled:
        await r.delete("rate_limit:schedule:active")
        return {"status": "disabled"}

    start_val = await r.get("rate_limit:schedule:start_hour")
    end_val = await r.get("rate_limit:schedule:end_hour")

    try:
        start_hour = int(start_val) if start_val is not None else 0
    except ValueError, TypeError:
        start_hour = 0

    try:
        end_hour = int(end_val) if end_val is not None else 6
    except ValueError, TypeError:
        end_hour = 6

    current_hour = datetime.now(UTC).hour

    if start_hour <= end_hour:
        in_window = start_hour <= current_hour < end_hour
    else:
        # Wraps midnight: e.g. 22–06
        in_window = current_hour >= start_hour or current_hour < end_hour

    if in_window:
        await r.set("rate_limit:schedule:active", "1")
        return {"status": "active", "hour": current_hour}
    else:
        await r.delete("rate_limit:schedule:active")
        return {"status": "inactive", "hour": current_hour}


# ── Log Cleanup ───────────────────────────────────────────────────────


async def log_cleanup_job(ctx: dict) -> dict:
    """Prune activity rows past retention; drop the pre-ADR-0031 Redis log buffer."""
    from core.activity import prune_activity
    from core.redis_client import get_redis
    from services.settings_store import get_int_setting

    # Idempotent: the system_logs list and its settings are gone after ADR 0031.
    await get_redis().delete("system_logs", "setting:log_max_entries", "setting:log_retention_days")

    retention_days = await get_int_setting("setting:activity_retention_days", 180)
    activity_pruned = 0
    if retention_days < 1:
        logger.warning("[log_cleanup_job] activity retention of %d days is invalid, nothing pruned", retention_days)
    else:
        activity_pruned = await prune_activity(retention_days)

    logger.info("[log_cleanup_job] pruned %d activity rows older than %d days", activity_pruned, retention_days)
    return {"activity_pruned": activity_pruned}


async def disk_monitor_job(ctx: dict) -> dict:
    """Cron: check disk space, set/clear Redis flag, emit event when low."""
    from core.config import settings
    from worker.constants import DISK_LOW_KEY
    from worker.helpers import check_disk_space

    disk_ok, free_gb = check_disk_space("/data", settings.disk_min_free_gb)
    r = ctx["redis"]

    if not disk_ok:
        await r.set(DISK_LOW_KEY, str(free_gb), ex=600)
        from core.events import EventType, emit_safe

        await emit_safe(
            EventType.SYSTEM_DISK_LOW,
            resource_type="system",
            free_gb=free_gb,
            threshold_gb=settings.disk_min_free_gb,
        )
        logger.warning("[disk_monitor] LOW: %.2f GB free (min %.1f GB)", free_gb, settings.disk_min_free_gb)
        return {"status": "low", "free_gb": free_gb}

    await r.delete(DISK_LOW_KEY)
    return {"status": "ok", "free_gb": free_gb}


async def adaptive_persist_job(ctx: dict) -> dict:
    """Persist dirty adaptive states from Redis to database."""
    from core.adaptive import adaptive_engine

    count = await adaptive_engine.persist_dirty()
    return {"persisted": count}


def _make_startup_log(label: str):
    async def _startup(ctx: dict) -> None:
        from core.redis_client import get_redis, init_redis

        try:
            r = get_redis()
        except RuntimeError:
            await init_redis()
            r = get_redis()
        ctx["redis"] = r
        logger.info("SAQ %s worker started", label)

    return _startup


_ingest_startup = _make_startup_log("ingest")
_cover_startup = _make_startup_log("cover")


async def _render_startup(ctx: dict) -> None:
    await _make_startup_log("render")(ctx)
    from plugins import init_plugins

    await init_plugins()


# ── SAQ Worker Factory ───────────────────────────────────────────────


def _build_cron_jobs() -> list[CronJob]:
    """Build CronJob list from the scheduled task catalog."""
    func_map = {
        "scheduled_scan_job": scheduled_scan_job,
        "reconciliation_job": reconciliation_job,
        "database_backup_job": database_backup_job,
        "check_followed_artists": check_followed_artists,
        "dedup_tier1_job": dedup_tier1_job,
        "dedup_tier2_job": dedup_tier2_job,
        "dedup_tier3_job": dedup_tier3_job,
        "retry_failed_downloads_job": retry_failed_downloads_job,
        "ehtag_sync_job": ehtag_sync_job,
        "subscription_scheduler": subscription_scheduler,
        "rate_limit_schedule_job": rate_limit_schedule_job,
        "trash_gc_job": trash_gc_job,
        "trash_purge_job": trash_purge_job,
        "log_cleanup_job": log_cleanup_job,
        "disk_monitor_job": disk_monitor_job,
        "memory_monitor_job": memory_monitor_job,
        "adaptive_persist_job": adaptive_persist_job,
        "novel_sync_job": novel_sync_job,
        "novel_index_job": novel_index_job,
    }
    jobs = []
    for t in CATALOG:
        func = func_map.get(t.job_name)
        if func is None:
            raise RuntimeError(f"Catalog entry {t.task_id!r} references unknown job {t.job_name!r}")
        jobs.append(CronJob(func, cron=t.default_cron, unique=t.saq_unique, timeout=t.saq_timeout))
    return jobs


def build_workers() -> tuple:
    """Build and return every SAQ Worker instance, one per queue.

    Queue objects are pre-registered in core.queue._queues so that enqueue()
    works immediately from startup() onwards without a separate init call.
    """
    from saq import Queue, Worker

    import core.queue as _cq
    from core.queue_config import (
        ALL_QUEUES,
        DEFAULT_CONCURRENCY,
        QUEUE_COVER,
        QUEUE_INGEST,
        QUEUE_INTERACTIVE,
        QUEUE_RENDER,
    )

    # Build queue objects and pre-register for enqueue() routing
    queues = {name: Queue.from_url(settings.redis_url, name=name) for name in ALL_QUEUES}
    _cq._queues = queues

    concurrency = {
        QUEUE_INTERACTIVE: env_int("WORKER_CONCURRENCY_INTERACTIVE", DEFAULT_CONCURRENCY[QUEUE_INTERACTIVE]),
        QUEUE_INGEST: env_int("WORKER_CONCURRENCY_INGEST", DEFAULT_CONCURRENCY[QUEUE_INGEST]),
        QUEUE_COVER: env_int("WORKER_CONCURRENCY_COVER", DEFAULT_CONCURRENCY[QUEUE_COVER]),
        QUEUE_RENDER: env_int("WORKER_CONCURRENCY_RENDER", DEFAULT_CONCURRENCY[QUEUE_RENDER]),
    }
    logger.info(
        "Worker concurrency — interactive: %d, ingest: %d, cover: %d, render: %d",
        concurrency[QUEUE_INTERACTIVE],
        concurrency[QUEUE_INGEST],
        concurrency[QUEUE_COVER],
        concurrency[QUEUE_RENDER],
    )

    worker_interactive = Worker(
        queues[QUEUE_INTERACTIVE],
        functions=[
            download_job,
            finalize_stopped_job,
            pixiv_collection_job,
            import_job,
            batch_import_job,
            rescan_library_job,
            rescan_gallery_job,
            rescan_by_path_job,
            move_library_path_job,
            reconcile_library_path_job,
            rescan_library_path_job,
            reconciliation_job,
            scheduled_scan_job,
            toggle_watcher_job,
            check_followed_artists,
            check_single_subscription,
            check_subscription_group,
            dedup_tier1_job,
            dedup_tier2_job,
            dedup_tier3_job,
            dedup_scan_job,
            rate_limit_schedule_job,
            retry_failed_downloads_job,
            trash_gc_job,
            trash_purge_job,
            ehtag_sync_job,
            log_cleanup_job,
            database_backup_job,
            ("gdl_upgrade_job", gdl_upgrade_job),
            ("gdl_rollback_job", gdl_rollback_job),
            disk_monitor_job,
            memory_monitor_job,
            adaptive_persist_job,
            novel_sync_job,
            novel_index_job,
        ],
        cron_jobs=_build_cron_jobs(),
        concurrency=concurrency[QUEUE_INTERACTIVE],
        startup=startup,
        shutdown=shutdown,
        before_process=[bind_job_request_id, trace_job_start],
        after_process=[trace_job_finish, after_process_hook],
    )

    worker_ingest = Worker(
        queues[QUEUE_INGEST],
        functions=[
            local_import_job,
            link_hash_job,
            # Routed to the cover queue now. Still registered here so cover
            # jobs already queued on ingest (or enqueued by an api container
            # that predates the cover queue) drain instead of failing.
            cover_thumbnail_job,
            auto_discover_job,
            explorer_folder_stats_job,
        ],
        concurrency=concurrency[QUEUE_INGEST],
        startup=_ingest_startup,
        before_process=[bind_job_request_id, trace_job_start],
        after_process=[trace_job_finish, after_process_hook],
    )

    worker_cover = Worker(
        queues[QUEUE_COVER],
        functions=[cover_thumbnail_job],
        concurrency=concurrency[QUEUE_COVER],
        startup=_cover_startup,
        before_process=[bind_job_request_id, trace_job_start],
        after_process=[trace_job_finish, after_process_hook],
    )

    worker_render = Worker(
        queues[QUEUE_RENDER],
        functions=[
            thumbnail_job,
            thumbhash_backfill_job,
        ],
        concurrency=concurrency[QUEUE_RENDER],
        startup=_render_startup,
        before_process=[bind_job_request_id, trace_job_start],
        after_process=[trace_job_finish, after_process_hook],
    )

    return worker_interactive, worker_ingest, worker_cover, worker_render


# Keep old name as alias for any external scripts that import it
build_worker = build_workers


__all__ = [
    "download_job",
    "finalize_stopped_job",
    "pixiv_collection_job",
    "import_job",
    "local_import_job",
    "batch_import_job",
    "rescan_library_job",
    "rescan_gallery_job",
    "link_hash_job",
    "rescan_by_path_job",
    "move_library_path_job",
    "reconcile_library_path_job",
    "rescan_library_path_job",
    "auto_discover_job",
    "scheduled_scan_job",
    "cover_thumbnail_job",
    "thumbnail_job",
    "reconciliation_job",
    "check_followed_artists",
    "check_single_subscription",
    "check_subscription_group",
    "subscription_scheduler",
    "dedup_tier1_job",
    "dedup_tier2_job",
    "dedup_tier3_job",
    "dedup_scan_job",
    "toggle_watcher_job",
    "rate_limit_schedule_job",
    "thumbhash_backfill_job",
    "retry_failed_downloads_job",
    "trash_gc_job",
    "trash_purge_job",
    "ehtag_sync_job",
    "log_cleanup_job",
    "database_backup_job",
    "gdl_upgrade_job",
    "gdl_rollback_job",
    "disk_monitor_job",
    "memory_monitor_job",
    "adaptive_persist_job",
    "novel_sync_job",
    "novel_index_job",
    "startup",
    "shutdown",
    "build_workers",
    "build_worker",
    # Internal helpers re-exported for tests
    "_extract_tags",
    "_normalize_tags",
    "_build_gallery",
    "upsert_metadata_gallery_tags",
    "_sha256",
    "compute_job_key",
    "enqueue_download_job",
]
