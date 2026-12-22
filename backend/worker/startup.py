"""The interactive worker's boot steps.

``worker.startup`` calls them and is the only place that defines their order.
Each step either aborts the boot by raising or says below that it only logs.

The package attribute ``worker.startup`` is that function, which shadows this
submodule: use ``from worker.startup import name``, or
``importlib.import_module("worker.startup")`` for the module object.
"""

import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from core.config import get_monitored_library_paths
from worker.download_stop import release_dead_collection_lock
from worker.gallery_dl_venv import ensure_venv, image_sync_loop
from worker.helpers import compute_job_key, enqueue_download_job, enqueue_finalize_stopped_job
from worker.liveness import detect_unclean_exit, start_run_marker

logger = logging.getLogger("worker")

# Imported before any SAQ worker starts, so every job this process runs starts later.
_PROCESS_STARTED_MS = time.time() * 1000


# ── Schema, connections, previous run ────────────────────────────────


async def verify_schema(ctx: dict) -> None:
    """Raises."""
    # Fail fast if the DB is not migrated to this image's schema head (e.g. a
    # stale/mismatched migrate step). Refuse to process jobs on a stale schema.
    from core.config import settings
    from core.schema_guard import assert_db_at_head

    await assert_db_at_head(settings.gdl_archive_dsn)


async def open_connections(ctx: dict) -> None:
    """Redis, activity recorder, telemetry sink. Raises."""
    from core.redis_client import get_redis, init_redis

    await init_redis()
    from core.activity import recorder

    recorder.start()
    from core.telemetry import sink as telemetry_sink

    telemetry_sink.start()
    r = get_redis()
    ctx["redis"] = r  # plain Redis client


async def _report_unclean_exit(r) -> None:
    """Emit + log when the previous run never reached ``shutdown()``.

    The 2026-08-13 kill stranded four local imports and produced no alert of any
    kind; the incident was only reconstructed afterwards from nginx logs. The
    marker carries the last memory sample the monitor took, which is what
    separates "killed for memory" from "host rebooted".
    """
    previous = await detect_unclean_exit(r)
    if previous is None:
        return

    from core.events import EventType, emit_safe

    await emit_safe(
        EventType.SYSTEM_WORKER_UNCLEAN_EXIT,
        resource_type="worker",
        started_at=previous.get("started_at"),
        last_sample_at=previous.get("last_sample_at"),
        last_anon_mb=previous.get("last_anon_mb"),
        last_pct=previous.get("last_pct"),
    )
    logger.error(
        "[liveness] previous worker run ended without shutting down (last sample: %s MB anon, %s%% at %s). "
        "An OOM kill of the worker process looks like this; check the memory alerts around that time.",
        previous.get("last_anon_mb", "unknown"),
        previous.get("last_pct", "unknown"),
        previous.get("last_sample_at", "unknown"),
    )


async def report_previous_run(ctx: dict) -> None:
    """Raises."""
    r = ctx["redis"]
    # Before anything else touches state: did the previous run get to shut down?
    # A leftover marker is the only evidence that survives an OOM kill of pid 1,
    # because the restart hands the container a fresh cgroup whose counters read
    # zero. Recovery below will quietly repair the damage, so report first.
    await _report_unclean_exit(r)
    await start_run_marker(r)


async def migrate_legacy_queue(ctx: dict) -> None:
    """Move all jobs from the legacy 'default' queue to the correct new queues.

    Runs once on startup. Safe to call repeatedly (no-op if queue is empty). Raises.
    """
    from core.queue_config import JOB_QUEUE_ROUTING, QUEUE_INTERACTIVE

    r = ctx["redis"]
    queue_len = await r.llen("saq:default:queued")
    if queue_len == 0:
        return

    logger.info("[startup] Migrating %d jobs from legacy 'default' queue...", queue_len)
    old_keys = await r.lrange("saq:default:queued", 0, -1)
    migrated = 0

    for raw_key in old_keys:
        key = raw_key.decode() if isinstance(raw_key, bytes) else raw_key
        try:
            job_data_raw = await r.get(key)
            if not job_data_raw:
                continue
            job_data = json.loads(job_data_raw)
            job_name = job_data.get("function", "")
            target = JOB_QUEUE_ROUTING.get(job_name, QUEUE_INTERACTIVE)
            new_key = key.replace("saq:job:default:", f"saq:job:{target}:", 1)
            job_data["queue"] = target
            await r.set(new_key, json.dumps(job_data))
            await r.rpush(f"saq:{target}:queued", new_key)
            if new_key != key:
                await r.delete(key)
            migrated += 1
        except Exception as exc:
            logger.warning("[startup] Could not migrate job %s: %s", key, exc)

    await r.delete("saq:default:queued")
    logger.info("[startup] Migrated %d / %d jobs from 'default' queue", migrated, len(old_keys))


# ── Logging, plugins, adaptive state ─────────────────────────────────


async def install_logging(ctx: dict) -> None:
    """Raises."""
    from core.log_handler import apply_log_level_from_redis
    from core.logging_setup import install_trace_handler

    install_trace_handler("worker")
    await apply_log_level_from_redis("worker")


async def load_plugins(ctx: dict) -> None:
    """Plugin registry and SiteConfig listener. Raises."""
    from plugins import init_plugins

    await init_plugins()
    from core.site_config import site_config_service

    await site_config_service.start_listener()
    logger.info("SiteConfigService listener started")


async def load_adaptive(ctx: dict) -> None:
    """Raises."""
    from core.adaptive import adaptive_engine

    loaded = await adaptive_engine.load_all_from_db()
    if loaded:
        logger.info("Loaded %d adaptive states from DB", loaded)


# ── gallery-dl and background tasks ──────────────────────────────────


async def _ensure_archive_table_schema() -> None:
    """Ensure all gallery-dl archive tables have the gallery_id FK column.

    Called at worker startup. Finds tables that gallery-dl auto-created
    without the Jyzrox extensions and upgrades them. Downloads also do this
    for their own category right before gallery-dl starts
    (``GalleryDlPlugin.download``); this pass covers categories reached only
    through another extractor.
    """
    from sqlalchemy import text

    from core.database import AsyncSessionLocal
    from plugins.builtin.gallery_dl._archive import ArchiveTableConflict, ensure_archive_table

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("""
            SELECT t.table_name
            FROM information_schema.columns t
            WHERE t.column_name = 'entry'
              AND t.table_schema = 'public'
              AND t.table_name NOT IN (
                  SELECT table_name FROM information_schema.columns
                  WHERE column_name = 'gallery_id' AND table_schema = 'public'
              )
        """)
        )
        tables = [row[0] for row in result]
        for table in tables:
            try:
                if await ensure_archive_table(session, table) == "upgraded":
                    logger.info("[archive] upgraded table '%s' with gallery_id FK", table)
            except ArchiveTableConflict:
                continue  # not a gallery-dl archive table (has more than the archive columns)
        await session.commit()


async def prepare_gallery_dl(ctx: dict) -> None:
    """Venv, image sync, egress check, archive tables. Failures are logged; boot continues."""
    # Initialize gallery-dl venv (before recovery — downloads need it)
    try:
        await ensure_venv()
    except Exception as exc:
        logger.error("gallery-dl venv initialization failed: %s", exc)
    # If the image ships a newer gallery-dl than the venv, sync it once downloads
    # are idle (guarded like an admin upgrade; never blocks startup).
    ctx["_gdl_image_sync_task"] = asyncio.ensure_future(image_sync_loop())
    # Log a black-holed IPv6 upstream or an inactive Happy Eyeballs patch
    # (both slow downloads silently); background, never blocks startup.
    from worker.egress_check import run_startup_checks

    ctx["_egress_check_task"] = asyncio.ensure_future(run_startup_checks())
    # Auto-upgrade archive tables created by gallery-dl without Jyzrox columns
    try:
        await _ensure_archive_table_schema()
    except Exception as exc:
        logger.warning("Archive table schema check failed (non-fatal): %s", exc)


async def _log_level_subscriber(ctx: dict) -> None:
    """Subscribe to log_level:changed pub/sub and apply new level when source==worker."""
    import core.log_handler as log_handler
    from core.redis_client import pubsub_listen_forever

    async def _apply(data) -> None:
        if isinstance(data, bytes):
            data = data.decode()
        payload = json.loads(data)
        if payload.get("source") == "worker":
            level = payload.get("level", "INFO").upper()
            logging.getLogger().setLevel(level)
            logger.info("[log_level_subscriber] Level changed to %s", level)

    async def _resync() -> None:
        """Re-read the persisted level after every (re)subscribe.

        Unlike the site_config cache there is no TTL here, so a change published
        while the connection was down would otherwise never be applied.
        """
        await log_handler.apply_log_level_from_redis("worker")

    await pubsub_listen_forever(
        log_handler.LOG_LEVEL_CHANNEL,
        _apply,
        on_subscribe=_resync,
        name="log_level_subscriber",
    )


async def start_log_level_subscriber(ctx: dict) -> None:
    """Raises."""
    # Start log level subscriber background task
    ctx["_log_level_task"] = asyncio.ensure_future(_log_level_subscriber(ctx))


# ── Stale state left by the previous process ─────────────────────────


async def clear_subscription_check_locks(redis) -> int:
    """One worker runs checks; locks left by a killed check would block it for 30 min."""
    keys = [k async for k in redis.scan_iter(match="subscription:check_lock:*")]
    if keys:
        await redis.delete(*keys)
    return len(keys)


async def clear_process_local_keys(ctx: dict) -> None:
    """Keys whose owner died with the previous process. Raises."""
    r = ctx["redis"]
    # Clean up ALL download semaphore keys (including dynamic gallery_dl:{domain} ones)
    sem_keys = [k async for k in r.scan_iter(match="download:sem:*")]
    if sem_keys:
        await r.delete(*sem_keys)
    # Clean up stale scan progress from previous runs
    await r.delete(
        "rescan:progress",
        "rescan:cancel",
        "dedup:progress:status",
        "dedup:progress:signal",
        "dedup:progress:current",
        "dedup:progress:total",
        "dedup:progress:tier",
        "dedup:progress:mode",
    )

    # Clean orphaned cancel/PID Redis keys (stale from previous session)
    cancel_keys = [k async for k in r.scan_iter(match="download:cancel:*")]
    if cancel_keys:
        await r.delete(*cancel_keys)
    pid_keys = [k async for k in r.scan_iter(match="download:pid:*")]
    if pid_keys:
        await r.delete(*pid_keys)
    # NOTE: do NOT delete download:pause:* — paused jobs are preserved
    # Pixiv author-sync locks hold the job id of a sync that cannot outlive
    # this process; left behind by a hard reboot they fail the recovered
    # delivery of that same job until their TTL expires.
    collection_locks = [k async for k in r.scan_iter(match="pixiv:collection:lock:*")]
    if collection_locks:
        await r.delete(*collection_locks)

    await clear_subscription_check_locks(r)


async def release_dead_queue_jobs(ctx: dict) -> None:
    """Failures are logged; boot continues.

    A SIGKILL leaves its jobs `active` in SAQ, which ignores an enqueue with the
    key of an unfinished job. Until the job timeout (1 h, 4 h for link hashing)
    the recovery steps below would be dropped without an error, and SAQ then
    aborts the job instead of retrying it.
    """
    from saq.job import Status

    from core.queue import get_all_queues

    released = 0
    try:
        for name, queue in get_all_queues().items():
            for raw_id in await ctx["redis"].lrange(f"saq:{name}:active", 0, -1):
                job_id = raw_id.decode() if isinstance(raw_id, bytes) else raw_id
                job = await queue.job(queue.job_key_from_id(job_id))
                # The other queues' workers may already be running jobs of this process.
                if (
                    job is None
                    or job.status not in (Status.ACTIVE, Status.ABORTING)
                    or job.started >= _PROCESS_STARTED_MS
                ):
                    continue
                await queue.finish(job, Status.ABORTED, error="worker process died")
                released += 1
    except Exception as exc:
        logger.error("Failed to release jobs of the previous worker process: %s", exc)
    if released:
        logger.warning("Released %d job(s) left active by the previous worker process", released)


# ── Download job recovery ────────────────────────────────────────────


@dataclass
class RecoveryReport:
    """What job recovery did, for the SYSTEM_WORKER_RECOVERED event."""

    running_strategy: str
    paused_strategy: str
    counts: dict[str, int]


async def _finish_stop_requested(r, job) -> bool:
    """Startup recovery for a job the user already stopped; True when it was handed over.

    A stop is a durable intent. Re-running such a job would download again what
    the user chose to keep, and failing it would drop the intent, so the job goes
    to ``finalize_stopped_job`` (BE-T19: enqueued before the caller commits). On
    an enqueue failure the job falls through to the normal recovery policy: the
    re-run sees the intent before it starts and takes the keep path without
    downloading, and the auto-retry selection never picks a stop-requested row.
    """
    from datetime import datetime

    if not isinstance(job.stop_requested_at, datetime):
        return False
    try:
        await release_dead_collection_lock(r, job)
        await enqueue_finalize_stopped_job(job.id)
    except Exception as exc:
        logger.error("Failed to hand stop-requested job %s to finalize: %s", job.id, exc)
        return False
    logger.info("Handed stop-requested job %s (%s) to finalize_stopped_job", job.id, job.status)
    return True


async def _recover_running(session, r, running_strategy: str, recovery_counts: dict[str, int]) -> set:
    """Returns the ids of the jobs it re-delivered."""
    from sqlalchemy import func, select, update

    from db.models import DownloadJob, Gallery

    # Jobs the running-job pass already re-delivered. They are committed as
    # `queued` before the stale-queued pass reads queued rows, so that pass must
    # skip them or each recovered job runs twice.
    redelivered_ids: set = set()

    # Recovery: running → queued (re-enqueue, not fail)
    running_jobs = (await session.execute(select(DownloadJob).where(DownloadJob.status == "running"))).scalars().all()
    if running_jobs:
        # Fix orphaned galleries stuck in "downloading" status (batch query)
        from db.models import Image

        gallery_ids = [job.gallery_id for job in running_jobs if job.gallery_id is not None]
        if gallery_ids:
            counts = {
                row[0]: row[1]
                for row in (
                    await session.execute(
                        select(Image.gallery_id, func.count())
                        .where(Image.gallery_id.in_(gallery_ids), Image.visibility == "active")
                        .group_by(Image.gallery_id)
                    )
                ).all()
            }
            for gid in gallery_ids:
                await session.execute(
                    update(Gallery)
                    .where(Gallery.id == gid, Gallery.download_status == "downloading")
                    .values(download_status="partial", pages=counts.get(gid, 0))
                )
            await session.commit()
            logger.info("Fixed %d orphaned downloading galleries", len(gallery_ids))

        # Re-enqueue or fail recovered jobs based on running_strategy
        for job in running_jobs:
            # Execution tokens are process-local fences. No owner survives
            # a worker restart, regardless of the selected recovery policy.
            job.admission_token = None
            if await _finish_stop_requested(r, job):
                # The user already stopped it: keep what it fetched instead
                # of re-running or failing it. Status stays `running` until
                # finalize_stopped_job ends it.
                recovery_counts["stop_finalized"] += 1
                continue
            if running_strategy == "auto_retry":
                job.retry_count = (job.retry_count or 0) + 1
                job_key = compute_job_key(job.id, job.retry_count)
                try:
                    await enqueue_download_job(job, job_key)
                    job.status = "queued"
                    job.error = None
                    job.finished_at = None
                    redelivered_ids.add(job.id)
                    recovery_counts["running_retried"] += 1
                    logger.info("Re-enqueued recovered running job %s (retry=%d)", job.id, job.retry_count)
                except Exception as exc:
                    job.status = "queued"
                    job.error = f"Startup redelivery pending: {exc}"
                    job.finished_at = None
                    logger.error("Failed to re-enqueue job %s: %s", job.id, exc)
            else:  # mark_failed
                job.status = "failed"
                job.error = "Marked failed by recovery policy"
                job.finished_at = datetime.now(UTC)
                recovery_counts["running_failed"] += 1
                logger.info("Marked running job %s as failed (recovery policy=mark_failed)", job.id)
        await session.commit()
        logger.info("Recovered %d stale running jobs from previous worker session", len(running_jobs))

    return redelivered_ids


async def _requeue_stale_queued(session, r, redelivered_ids: set, recovery_counts: dict[str, int]) -> None:
    from sqlalchemy import select

    from db.models import DownloadJob

    # Re-enqueue stale "queued" jobs that survived a crash
    stale_queued = [
        job
        for job in (await session.execute(select(DownloadJob).where(DownloadJob.status == "queued"))).scalars().all()
        if job.id not in redelivered_ids
    ]
    if stale_queued:
        for job in stale_queued:
            job.admission_token = None
            if await _finish_stop_requested(r, job):
                recovery_counts["stop_finalized"] += 1
                continue
            job_key = f"dispatch:{job.id}:{uuid.uuid4()}"
            try:
                await enqueue_download_job(job, job_key)
                recovery_counts["queued_requeued"] += 1
                logger.info("Re-enqueued stale queued job %s", job.id)
            except Exception as exc:
                # Queue delivery loss is not a failed download. Preserve
                # the durable queued row for cron/startup repair.
                job.error = f"Startup redelivery pending: {exc}"
                job.finished_at = None
                logger.error("Failed to re-enqueue job %s: %s", job.id, exc)
        await session.commit()
        logger.info("Processed %d stale queued jobs", len(stale_queued))


async def _recover_paused(session, r, paused_strategy: str, recovery_counts: dict[str, int]) -> None:
    from sqlalchemy import select

    from db.models import DownloadJob, Subscription

    # Paused jobs: apply paused_strategy (keep_paused / auto_retry / mark_failed)
    # keep_paused: re-enqueue so SAQ result is written (pause gate catches them).
    # This ensures the resume endpoint can detect "coroutine dead" and re-enqueue properly.
    # Without this, resume after restart thinks the coroutine is alive and sets status
    # to "running" without re-enqueueing — leaving the job stuck forever.
    paused_jobs = (await session.execute(select(DownloadJob).where(DownloadJob.status == "paused"))).scalars().all()
    paused_sub_ids = set(
        (await session.execute(select(Subscription.id).where(Subscription.paused_at.is_not(None)))).scalars().all()
    )
    if paused_jobs:
        for job in paused_jobs:
            job.admission_token = None
            if await _finish_stop_requested(r, job):
                await r.delete(f"download:pause:{job.id}")
                recovery_counts["stop_finalized"] += 1
                continue
            job_sub_paused = job.subscription_id is not None and job.subscription_id in paused_sub_ids
            if job_sub_paused:
                # Resume re-enqueues token-less paused rows, so nothing is queued now.
                logger.info("kept paused: subscription %d is paused", job.subscription_id)
                recovery_counts["paused_kept"] += 1
                continue
            if paused_strategy == "keep_paused":
                job_key = compute_job_key(job.id, job.retry_count)
                try:
                    await enqueue_download_job(job, job_key)
                    recovery_counts["paused_kept"] += 1
                    logger.info("Re-enqueued paused job %s (pause gate will catch it)", job.id)
                except Exception as exc:
                    logger.error("Failed to re-enqueue paused job %s: %s", job.id, exc)
            elif paused_strategy == "auto_retry":
                await r.delete(f"download:pause:{job.id}")
                job.retry_count = (job.retry_count or 0) + 1
                job_key = compute_job_key(job.id, job.retry_count)
                try:
                    await enqueue_download_job(job, job_key)
                    job.status = "queued"
                    job.error = None
                    job.finished_at = None
                    recovery_counts["paused_retried"] += 1
                    logger.info("Re-enqueued paused job %s as retry (retry=%d)", job.id, job.retry_count)
                except Exception as exc:
                    job.status = "failed"
                    job.error = f"Re-enqueue failed on startup: {exc}"
                    job.finished_at = datetime.now(UTC)
                    logger.error("Failed to re-enqueue paused job %s: %s", job.id, exc)
            else:  # mark_failed
                await r.delete(f"download:pause:{job.id}")
                job.status = "failed"
                job.error = "Marked failed by recovery policy"
                job.finished_at = datetime.now(UTC)
                recovery_counts["paused_failed"] += 1
                logger.info("Marked paused job %s as failed (recovery policy=mark_failed)", job.id)
        await session.commit()
        logger.info("Processed %d paused jobs from previous session (strategy=%s)", len(paused_jobs), paused_strategy)


async def recover_download_jobs(ctx: dict) -> RecoveryReport:
    """Running, then queued, then paused jobs, each phase committing on its own. Raises."""
    r = ctx["redis"]
    running_strategy = ((await r.get("setting:recovery_running")) or b"auto_retry").decode()
    paused_strategy = ((await r.get("setting:recovery_paused")) or b"keep_paused").decode()
    if running_strategy not in ("auto_retry", "mark_failed"):
        running_strategy = "auto_retry"
    if paused_strategy not in ("keep_paused", "auto_retry", "mark_failed"):
        paused_strategy = "keep_paused"
    recovery_counts = {
        "running_retried": 0,
        "running_failed": 0,
        "paused_kept": 0,
        "paused_retried": 0,
        "paused_failed": 0,
        "queued_requeued": 0,
        "stop_finalized": 0,
    }

    from core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        redelivered_ids = await _recover_running(session, r, running_strategy, recovery_counts)
        await _requeue_stale_queued(session, r, redelivered_ids, recovery_counts)
        await _recover_paused(session, r, paused_strategy, recovery_counts)
    return RecoveryReport(running_strategy, paused_strategy, recovery_counts)


async def reset_subscription_groups(ctx: dict) -> None:
    """Raises."""
    from sqlalchemy import update

    from core.database import AsyncSessionLocal
    from db.models import SubscriptionGroup

    async with AsyncSessionLocal() as session:
        # Reset stuck subscription groups from previous worker session
        await session.execute(
            update(SubscriptionGroup).where(SubscriptionGroup.status == "running").values(status="idle")
        )
        await session.commit()
        logger.info("Reset stuck subscription groups to idle")


# ── Repairs that must not stop the boot ──────────────────────────────


async def release_admission_tokens(ctx: dict) -> None:
    """Failures are logged; boot continues."""
    from core.database import AsyncSessionLocal

    # A crash can occur after a terminal status commit but before the worker's
    # finally block releases its token. Clear every remaining process-local
    # fence, not only rows selected by the recovery policies above.
    try:
        from services.download_admission import DownloadAdmission

        async with AsyncSessionLocal() as session:
            cleared_tokens = await DownloadAdmission(session).recover_stale_tokens()
        if cleared_tokens:
            logger.info("Cleared %d stale download admission token(s)", cleared_tokens)
    except Exception as exc:
        logger.error("Failed to clear stale download admission tokens: %s", exc)


async def _sweep_orphan_repair_archives() -> int:
    """Merge or drop the repair shadow tables of jobs that are over.

    A repair run's shadow archive is merged into the real table and dropped when
    the run is kept, aborted or cleaned up. A worker killed in between leaves the
    table behind, and nothing else would ever read it. A job that is still
    queued, running or paused owns its shadow. Otherwise the rows are merged when
    the run completed and its gallery still exists (they stay unlinked; a retry
    links them by job id) and dropped when it was discarded: a cancel rolled the
    imports back, so archiving them would leave holes.
    """
    from sqlalchemy import select

    from core.database import AsyncSessionLocal
    from db.models import DownloadJob, Gallery
    from plugins.builtin.gallery_dl._archive import (
        drop_repair_archive,
        list_repair_archive_tables,
        merge_repair_archive,
        parse_repair_archive_name,
    )

    handled = 0
    async with AsyncSessionLocal() as session:
        for shadow in await list_repair_archive_tables(session):
            parsed = parse_repair_archive_name(shadow)
            if parsed is None:
                continue
            real, job_uuid = parsed
            job = (
                await session.execute(
                    select(DownloadJob.status, DownloadJob.gallery_id).where(DownloadJob.id == job_uuid)
                )
            ).one_or_none()
            if job is not None and job.status in ("queued", "running", "paused"):
                continue
            try:
                keep_rows = False
                if job is not None and job.status in ("done", "partial", "failed") and job.gallery_id is not None:
                    keep_rows = (
                        await session.execute(
                            select(Gallery.id).where(Gallery.id == job.gallery_id, Gallery.deleted_at.is_(None))
                        )
                    ).scalar_one_or_none() is not None
                if keep_rows:
                    try:
                        async with session.begin_nested():
                            await merge_repair_archive(session, real, shadow)
                    except Exception as exc:  # the real table may be gone or truncated out of the name
                        logger.warning("[archive] could not merge orphan repair table %s: %s", shadow, exc)
                await drop_repair_archive(session, shadow)
                await session.commit()
                handled += 1
            except Exception as exc:
                await session.rollback()
                logger.warning("[archive] could not clear orphan repair table %s: %s", shadow, exc)
    return handled


async def sweep_repair_archives(ctx: dict) -> None:
    """Failures are logged; boot continues."""
    # A worker killed mid-repair leaves its shadow archive table behind.
    try:
        swept = await _sweep_orphan_repair_archives()
        if swept:
            logger.info("Cleared %d orphaned repair archive table(s)", swept)
    except Exception as exc:
        logger.error("Failed to sweep orphaned repair archive tables: %s", exc)


async def _settle_orphan_downloading_galleries() -> int:
    """Settle every live gallery left on ``downloading`` by a job that is no longer active.

    The running-job recovery only reaches galleries of jobs that are still
    ``running``. A worker killed after a stop claimed its job ``done`` (or after
    any other terminal write, before finalize) leaves the gallery stuck.
    Nothing executes during startup, so every such gallery is stale.
    """
    from sqlalchemy import select

    from core.database import AsyncSessionLocal
    from db.models import Gallery
    from services.gallery_lifecycle import settle_stale_downloading_galleries

    async with AsyncSessionLocal() as session:
        gallery_ids = list(
            (
                await session.execute(
                    select(Gallery.id).where(Gallery.download_status == "downloading", Gallery.deleted_at.is_(None))
                )
            ).scalars()
        )
        settled = await settle_stale_downloading_galleries(session, gallery_ids)
        await session.commit()
    return settled


async def settle_downloading_galleries(ctx: dict) -> None:
    """Failures are logged; boot continues."""
    # A job that ended without finalizing its gallery leaves it on `downloading`.
    try:
        settled = await _settle_orphan_downloading_galleries()
        if settled:
            logger.info("Settled %d gallery(ies) stuck on downloading", settled)
    except Exception as exc:
        logger.error("Failed to settle galleries stuck on downloading: %s", exc)


async def requeue_imports(ctx: dict) -> int:
    """Number requeued. Failures are logged and count as 0; boot continues."""
    # HR-019: a SIGKILL (container OOM) kills local_import_job before its
    # terminal-status write, leaving the gallery on `importing` with no queue
    # entry and no scan path that will ever retry it. Startup is the moment
    # right after the death that stranded it. Guarded so a recovery failure
    # never blocks the worker from booting.
    try:
        from worker.import_recovery import requeue_orphaned_imports

        return (await requeue_orphaned_imports(ctx))["requeued"]
    except Exception as exc:
        logger.error("Failed to requeue orphaned local imports: %s", exc)
        return 0


# ── Announce and resume work ─────────────────────────────────────────


async def announce_recovery(ctx: dict, report: RecoveryReport) -> None:
    """Raises."""
    from core.events import EventType, emit_safe

    await emit_safe(
        EventType.SYSTEM_WORKER_RECOVERED,
        resource_type="system",
        running_strategy=report.running_strategy,
        paused_strategy=report.paused_strategy,
        **report.counts,
    )


async def remove_orphan_configs(ctx: dict) -> None:
    """Raises; a file that cannot be removed is skipped."""
    # Clean up orphaned per-job config files
    import glob as _glob

    orphan_configs = _glob.glob("/app/config/gallery-dl-*.json")
    if orphan_configs:
        for cfg_path in orphan_configs:
            try:
                os.remove(cfg_path)
            except OSError:
                pass
        logger.info("Cleaned up %d orphaned gallery-dl config files", len(orphan_configs))


async def start_watcher(ctx: dict) -> None:
    """Raises."""
    from core.config import settings

    # The watcher and its starter stay with toggle_watcher_job in the package.
    from worker import _start_library_watcher

    r = ctx["redis"]
    # Start file system watcher.
    # Honour the runtime override stored by toggle_monitor; fall back to the
    # static config flag when no override has been set yet.
    watcher_enabled_raw = await r.get("watcher:enabled")
    if watcher_enabled_raw is None:
        # No override stored — initialise from config and persist it.
        watcher_should_start = settings.library_monitor_enabled
        await r.set("watcher:enabled", "1" if watcher_should_start else "0")
    else:
        watcher_should_start = watcher_enabled_raw not in (b"0", "0")

    if watcher_should_start:
        await _start_library_watcher(r, await get_monitored_library_paths())


async def enqueue_boot_jobs(ctx: dict) -> None:
    """Raises."""
    # Jobs that were marked run_at_startup=True in the old config.
    import core.queue as _q

    await _q.enqueue("ehtag_sync_job")
    await _q.enqueue("disk_monitor_job")
