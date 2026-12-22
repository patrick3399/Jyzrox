"""Download job for the worker package."""

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from core.config import settings
from core.events import EventType, emit_safe
from services.credential import get_credential
from services.download_admission import DownloadAdmission, admission_key_for
from services.download_mode import REPAIR, effective_mode
from services.download_stop import claim_stop_finish, read_stop_intent
from services.subscription_pause import halt_subscription_for_job
from worker.constants import _IMAGE_EXTS, _MEDIA_EXTS, DISK_LOW_KEY, logger
from worker.download_outcome import (
    Outcome,
    _import_outcome,
    _postprocess_failure_status,  # noqa: F401 - imported from here by tests
    _run_fetched_count,
    cancelled_outcome,
    decide_verdict,
    failed_outcome,
    postprocess_failure_outcome,
)
from worker.download_prepare import JobState, build_plugin_options, load_job_state
from worker.download_progress import build_final_progress, is_already_saved, make_progress_callback
from worker.helpers import (
    _set_job_progress,
    _set_job_status,
    _validate_image_magic,
    check_disk_space,
    enqueue_finalize_stopped_job,
)

# Names gallery-dl and its post-processors leave while a file is still being written.
_STAGING_TEMP_SUFFIXES = (".part", ".ytdl", ".tmp")
# yt-dlp intermediates: `name.temp.mp4` and per-format fragments `name.f137.mp4`.
_STAGING_YTDLP_FRAGMENT_RE = re.compile(r"\.f\d+\.")


async def _link_already_saved_gallery(db_job_id: str | None, url: str, source_id: str) -> dict | None:
    """Find the live gallery a fully archive-skipped run belongs to.

    A run that downloads nothing never reaches the importer, so the job would
    carry no gallery link. Resolve the URL identity read-only and attach the
    existing gallery to the job so the queue can point at it. Trashed
    galleries are not linked (BE-T17). Returns ``{"gallery_id", "title",
    "pages"}`` or ``None``; never raises.
    """
    if source_id != "gallery_dl":
        return None
    try:
        from sqlalchemy import select as sa_select

        from core.database import AsyncSessionLocal
        from db.models import DownloadJob, Gallery
        from plugins.builtin.gallery_dl._identity import resolve_url_identity

        identity = resolve_url_identity(url)
        if identity is None or identity.is_account:
            return None
        async with AsyncSessionLocal() as session:
            gallery = (
                await session.execute(
                    sa_select(Gallery.id, Gallery.title, Gallery.pages).where(
                        Gallery.source == identity.source,
                        Gallery.source_id == identity.source_id,
                        Gallery.deleted_at.is_(None),
                    )
                )
            ).one_or_none()
            if gallery is None:
                return None
            if db_job_id:
                job = await session.get(DownloadJob, uuid.UUID(db_job_id))
                if job is not None and job.gallery_id is None:
                    job.gallery_id = gallery.id
                    await session.commit()
            return {"gallery_id": gallery.id, "title": gallery.title, "pages": gallery.pages}
    except Exception as exc:
        logger.warning("[download] could not link already-saved gallery for %s: %s", url, exc)
        return None


async def _is_job_cancelled_in_db(db_job_id: str | None) -> bool:
    """Read the authoritative DB status for a DownloadJob.

    Used immediately before finalization (HR-005): the Redis cancel flag
    used by the earlier post-download guards can be evicted (Redis runs
    allkeys-lru in this deployment), so the last check before mutating the
    gallery must consult the DB row directly. DB `cancelled` always wins
    over a completed download.
    """
    if not db_job_id:
        return False
    from core.database import AsyncSessionLocal
    from db.models import DownloadJob

    try:
        async with AsyncSessionLocal() as session:
            job = await session.get(DownloadJob, uuid.UUID(db_job_id))
            return bool(job and job.status == "cancelled")
    except Exception as exc:  # noqa: BLE001 - defensive, must never block finalize on lookup error
        logger.error("[download] failed to read job status for cancel check: %s", exc)
        return False


async def _writeback_cookies(
    credentials: dict | str | None, job_id: str, accounts: dict[str, str] | None = None
) -> None:
    """Read cookie update files written by gallery-dl's cookies-update PP and save to DB.

    ``accounts`` maps each source to the account its cookies were loaded from
    when the job started. The refreshed cookies go back to that account, not to
    whichever one is active by the time the job ends.
    """
    import http.cookiejar

    if not isinstance(credentials, dict):
        return

    from plugins.builtin.gallery_dl._sites import cookie_writeback_path, get_site_config
    from services.credential import DEFAULT_ACCOUNT, set_credential_for_account

    for src in credentials:
        cfg = get_site_config(src)
        if cfg.credential_type != "cookies":
            continue
        cookie_path = Path(cookie_writeback_path(job_id, src))
        if not cookie_path.exists():
            continue
        try:
            jar = http.cookiejar.MozillaCookieJar(str(cookie_path))
            jar.load(ignore_discard=True, ignore_expires=True)
            updated = {c.name: c.value for c in jar}
            if updated:
                original_raw = credentials.get(src, "{}")
                try:
                    original = json.loads(original_raw) if isinstance(original_raw, str) else {}
                except json.JSONDecodeError, TypeError:
                    original = {}
                if updated != original:
                    account = (accounts or {}).get(src, DEFAULT_ACCOUNT)
                    if await set_credential_for_account(src, account, json.dumps(updated), "cookies"):
                        logger.info("[download] cookies updated for %s/%s (%d cookies)", src, account, len(updated))
                    else:
                        logger.info(
                            "[download] %s/%s was removed during the job; refreshed cookies dropped", src, account
                        )
        except Exception as exc:
            logger.warning("[download] failed to update cookies for %s: %s", src, exc)
        finally:
            cookie_path.unlink(missing_ok=True)


async def _load_credentials(plugin) -> tuple[dict | str | None, dict[str, str]]:
    """Return the plugin's credentials and, per source, the account each value came from.

    Value and account come from one read, so a switch of the active account
    between two lookups cannot pair one account's cookies with another's name.
    """
    if not plugin.meta.needs_all_credentials:
        return await get_credential(plugin.meta.source_id), {}

    from services.credential import get_active_credential, list_credentials

    values: dict[str, str] = {}
    accounts: dict[str, str] = {}
    for entry in await list_credentials():
        active = await get_active_credential(entry["source"])
        if active:
            values[entry["source"]] = active.value
            accounts[entry["source"]] = active.account
    return values, accounts


def make_pause_check(redis, key: str | None):
    # Lazy: services.download_pause imports worker.helpers, whose package init imports this module.
    from services.download_pause import PAUSE_KEY_TTL

    async def pause_check() -> bool:
        if not key:
            return False
        try:
            val = await redis.get(key)
            if val is not None:
                # Keep the signal alive while the job waits; only a dead worker lets it lapse,
                # and recovery then rebuilds the job from its durable `paused` row.
                await redis.expire(key, PAUSE_KEY_TTL)
            return val is not None
        except Exception:
            return False  # fail open

    return pause_check


async def _set_subscription_result(
    db_job_id: str | None,
    status: str,
    error: str | None = None,
    *,
    advance_success: bool = True,
    boundary: datetime | None = None,
) -> None:
    """Update subscription status after the associated download reaches a terminal state.

    advance_success=False suppresses the last_success_at update even when status="done".
    Use this when gallery-dl returned 0 downloaded + 0 skipped: the run produced no
    evidence the source was actually checked (date-after may have filtered everything),
    so advancing the cutoff would self-poison the next incremental check.

    status="stopped" is a user ending the run early and keeping what it fetched.
    ``boundary`` (the run's start) becomes the new ``last_success_at`` unless the
    subscription already has a later one, so the next check fetches only what is
    newer and the history the user gave up is not pulled back. Without a boundary
    a stop leaves ``last_success_at`` alone.

    A repair job never moves ``last_success_at`` whatever its status: it re-fetches
    what a subscription already covers and owns no boundary.
    """
    if not db_job_id:
        return
    try:
        from sqlalchemy import func, update

        from core.database import AsyncSessionLocal
        from db.models import DownloadJob, Subscription

        async with AsyncSessionLocal() as session:
            job = await session.get(DownloadJob, uuid.UUID(db_job_id))
            if not job or not job.subscription_id:
                return
            subscription_id = job.subscription_id
            job_mode = effective_mode(
                job.mode if isinstance(job.mode, str) else None,
                job.options if isinstance(job.options, dict) else None,
            )
            values = {
                "last_status": status,
                "last_error": error[:500] if error else None,
            }
            if job_mode == REPAIR:
                pass
            elif status == "stopped":
                if boundary is not None:
                    values["last_success_at"] = func.greatest(
                        func.coalesce(Subscription.last_success_at, boundary), boundary
                    )
            elif status == "done" and advance_success:
                values["last_success_at"] = datetime.now(UTC)
            if status == "done" and job_mode != REPAIR:
                values["halt_count"] = 0
            await session.execute(update(Subscription).where(Subscription.id == subscription_id).values(**values))
            await session.commit()

        # DL-007: track consecutive failures (alert + backoff for chronic ones)
        from services.subscription_health import record_check_result

        await record_check_result(subscription_id, status)
    except Exception as exc:
        logger.warning("[download] failed to update subscription result: %s", exc)


async def _enqueue_admission_redelivery(
    *,
    job_id: str,
    url: str,
    source: str,
    options: dict | None,
    total: int | None,
    delay_seconds: float,
) -> None:
    import core.queue

    await core.queue.enqueue(
        "download_job",
        _job_id=f"dispatch:{job_id}:{uuid.uuid4()}",
        _timeout=settings.download_job_timeout,
        _scheduled=int(time.time() + max(0.0, delay_seconds)),
        _ttl=-1,
        url=url,
        source=source,
        options=options,
        db_job_id=job_id,
        total=total,
    )


async def _wake_next_admission(key: str) -> None:
    """Best-effort immediate transport delivery for the oldest waiter."""
    from sqlalchemy import select

    from core.database import AsyncSessionLocal
    from db.models import DownloadJob

    try:
        async with asyncio.timeout(2):
            async with AsyncSessionLocal() as session:
                job = (
                    await session.execute(
                        select(DownloadJob)
                        .where(
                            DownloadJob.admission_key == key,
                            DownloadJob.status == "queued",
                            DownloadJob.admission_token.is_(None),
                        )
                        .order_by(DownloadJob.admission_ticket.asc(), DownloadJob.id.asc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if job is None:
                    return
                await _enqueue_admission_redelivery(
                    job_id=str(job.id),
                    url=job.url,
                    source=job.source or "",
                    options=job.options if isinstance(job.options, dict) else None,
                    total=(job.progress or {}).get("total"),
                    delay_seconds=0,
                )
    except Exception as exc:
        logger.warning("[download] failed to wake admission waiter for %s: %s", key, exc)


async def _admission_token_valid(job_id: str, token: uuid.UUID) -> bool:
    from core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        return await DownloadAdmission(session).token_is_valid(job_id, token)


async def _stop_intent(db_job_id: str | None) -> str | None:
    """Durable intent of the job (``"cancel"``, ``"stop"`` or ``None``); never raises."""
    if not db_job_id:
        return None
    return await read_stop_intent(db_job_id)


def _list_staged_media(target_dir: Path) -> list[Path]:
    """Finished media files in a staging dir, skipping what is still being written."""
    if not target_dir.exists():
        return []
    found: list[Path] = []
    for path in sorted(target_dir.rglob("*")):
        name = path.name
        if name.startswith(".") or name.endswith(_STAGING_TEMP_SUFFIXES):
            continue
        if ".temp." in name or _STAGING_YTDLP_FRAGMENT_RE.search(name):
            continue
        if path.suffix.lower() not in _MEDIA_EXTS:
            continue
        if path.is_file():
            found.append(path)
    return found


def _remove_corrupt_images(target_dir: Path) -> list[tuple[str, int]]:
    """Validate images under target_dir and unlink corrupt ones; sync, run in a thread.

    Returns (file name, page number) for each removed file, in sorted path order.
    """
    removed: list[tuple[str, int]] = []
    for f in sorted(target_dir.rglob("*")):
        if f.suffix.lower() in _IMAGE_EXTS and f.is_file():
            if not _validate_image_magic(f):
                # Page number = last digit run of the stem; a Weibo name like
                # `<post_id>_01` must not parse as the concatenation of both runs.
                digit_runs = re.findall(r"\d+", f.stem)
                page_num = int(digit_runs[-1].lstrip("0") or "0") if digit_runs else 0
                f.unlink(missing_ok=True)
                removed.append((f.name, page_num))
    return removed


async def _import_staged_leftovers(importer, target_dir: Path, on_file) -> int:
    """Import the finished files in staging that never reached the importer.

    gallery-dl records a file in the archive before its ``after`` hook prints
    ``JYZROX_FILE``, so a run ended between the two leaves a file that is archived,
    on disk and unknown to the importer. Importing it here keeps the archive and
    the gallery in agreement. ``on_file`` creates the gallery when none exists
    yet. Returns how many files were handed over.
    """
    handed = 0
    for path in await asyncio.to_thread(_list_staged_media, target_dir):
        # Both checks are cheap and skip a file before it is hashed. A known name
        # means the gallery already holds it (`is True`: loose test doubles).
        if importer.has_processed(path) or importer.is_known_filename(path) is True:
            continue
        try:
            await on_file(path)
            handed += 1
        except Exception as exc:
            logger.warning("[download] could not import staged leftover %s: %s", path.name, exc)
    if handed:
        logger.info("[download] imported %d staged leftover file(s) from %s", handed, target_dir)
    return handed


def _count(value) -> int:
    """An int counter, or 0 for anything else (loose test doubles)."""
    return value if type(value) is int else 0


async def _finish_stopped(
    *,
    importer,
    target_dir: Path,
    url: str,
    plugin,
    on_file,
    db_job_id: str | None,
    mode: str,
    started_at: datetime,
    boundary: datetime | None,
    credentials,
    credential_accounts: dict[str, str] | None,
    result,
) -> dict:
    """Keep what a user-stopped run fetched and end the job ``done``.

    A failure before the claim must not leave the job running with nobody to
    finish it, so it hands the job to ``finalize_stopped_job``: once this
    execution releases its admission token that task redoes the keep path from
    the database state. After the claim the job is ``done`` and that task would
    ignore it, so a failure there settles the gallery here instead.
    """
    state = {"claimed": False}
    try:
        return await _finish_stopped_inner(
            state=state,
            importer=importer,
            target_dir=target_dir,
            url=url,
            plugin=plugin,
            on_file=on_file,
            db_job_id=db_job_id,
            mode=mode,
            started_at=started_at,
            boundary=boundary,
            credentials=credentials,
            credential_accounts=credential_accounts,
            result=result,
        )
    except Exception as exc:
        logger.error("[download] keep path failed for stopped job %s: %s", db_job_id, exc, exc_info=True)
        if state["claimed"]:
            await _settle_claimed_gallery(importer, db_job_id)
            return {"status": "done", "outcome": "stopped", "error": str(exc)}
        if db_job_id:
            try:
                await enqueue_finalize_stopped_job(db_job_id)
            except Exception as enqueue_exc:
                logger.error("[download] could not hand stopped job %s to finalize: %s", db_job_id, enqueue_exc)
        return {"status": "stopping", "error": str(exc)}


async def _settle_claimed_gallery(importer, db_job_id: str | None) -> None:
    """Take a claimed stop's gallery off ``downloading`` when its keep path broke.

    Best effort; what it cannot settle, worker startup does.
    """
    gallery_id = getattr(importer, "gallery_id", None)
    if not gallery_id or getattr(importer, "skipped_trashed", False) is True:
        return
    try:
        from core.database import AsyncSessionLocal
        from services.gallery_lifecycle import settle_stale_downloading_galleries

        async with AsyncSessionLocal() as session:
            await settle_stale_downloading_galleries(session, [gallery_id])
            await session.commit()
    except Exception as exc:
        logger.error("[download] could not settle gallery %s of stopped job %s: %s", gallery_id, db_job_id, exc)


async def _finish_stopped_inner(
    *,
    state: dict,
    importer,
    target_dir: Path,
    url: str,
    plugin,
    on_file,
    db_job_id: str | None,
    mode: str,
    started_at: datetime,
    boundary: datetime | None,
    credentials,
    credential_accounts: dict[str, str] | None,
    result,
) -> dict:
    # 1. Files gallery-dl archived and left in staging without printing them (B1).
    await _import_staged_leftovers(importer, target_dir, on_file)

    # 2. Claim: end the job `done` before the gallery is touched. A cancel that
    # committed first wins (HR-005, A2) and discards the run; once claimed, a
    # cancel is refused, so the job can never end `cancelled` with a kept gallery
    # or `done` with a discarded one.
    claim = await claim_stop_finish(db_job_id) if db_job_id else "claimed"
    if claim == "cancelled":
        await importer.cleanup()
        await _set_subscription_result(db_job_id, "cancelled")
        logger.info("[download] cancelled after stop (keep-path claim): %s", url)
        return {"status": "cancelled"}
    if claim != "claimed":
        logger.warning("[download] stop keep path of %s found the job %s; leaving it", db_job_id, claim)
        return {"status": claim}
    state["claimed"] = True

    # 3. The subscription boundary moves to the run start, never backwards. Before
    # the gallery work: the job is already `done`, so nothing would redo it.
    await _set_subscription_result(db_job_id, "stopped", boundary=boundary)

    # 4. Keep. No gallery (stopped before anything imported) or a trashed one
    # (BE-T17) leaves nothing to keep, and the archive rows this run wrote would
    # make the next run skip files that were never imported (E5).
    gallery_id = None
    if importer.gallery_id and getattr(importer, "skipped_trashed", False) is not True:
        try:
            gallery_id = await importer.finalize_kept(target_dir, mode=mode)
        except Exception as exc:
            # The job is claimed, so no hand-off would redo this: abort settles the gallery
            # (and if abort fails too, _finish_stopped does).
            logger.error("[download] keep path failed for stopped job %s: %s", db_job_id, exc, exc_info=True)
            await importer.abort()
    else:
        from worker.progressive import _rmtree_staging_dir

        if getattr(plugin.meta, "source_id", None) == "gallery_dl" and not importer.source:
            # The archive table is named after the source; a run that never created
            # a gallery has none yet, so without it the discard would find no table.
            try:
                from plugins.builtin.gallery_dl._identity import resolve_url_identity

                identity = resolve_url_identity(url)
                if identity is not None:
                    importer.source = identity.source
            except Exception as exc:
                logger.warning("[download] could not resolve archive source for %s: %s", url, exc)
        await importer.discard_unlinked_archive_entries()
        await asyncio.to_thread(_rmtree_staging_dir, target_dir)

    # 5. Cookie writeback, as for a finished run.
    if db_job_id:
        try:
            await _writeback_cookies(credentials, db_job_id, credential_accounts)
        except Exception as exc:
            logger.warning("[download] cookie writeback failed: %s", exc)

    # 6. A stop always ends `done` (never failed/partial, which auto-retry would
    # resume — A10); progress.outcome tells the UI what happened.
    import_failures, kept = _import_outcome(importer)
    fetched = _count(getattr(result, "downloaded", None)) or kept
    skipped = max(_count(getattr(result, "total", None)) - _count(getattr(result, "downloaded", None)), 0)
    progress: dict = {
        "total": fetched,
        "downloaded": fetched,
        "skipped": skipped,
        "started_at": started_at.isoformat(),
        "last_update_at": datetime.now(UTC).isoformat(),
        "status_text": f"Stopped — kept {kept}",
        "gdl_state": "done",
        "outcome": "stopped",
    }
    importer_skip = {
        "duplicate": _count(importer.skipped_duplicate_count),
        "excluded": _count(importer.skipped_excluded_count),
        "invalid": _count(importer.skipped_invalid_count),
    }
    if any(importer_skip.values()):
        progress["import_skipped"] = importer_skip
    if isinstance(importer.title, str) and importer.title:
        progress["title"] = importer.title
    if gallery_id:
        progress["gallery_id"] = gallery_id
    if import_failures:
        progress["import_failures"] = {
            "count": len(import_failures),
            "success": kept,
            "details": list(import_failures[:10]),
        }
    # The claim already set `done`; this write publishes the final progress with it.
    await _set_job_progress(db_job_id, progress)

    # 7. Library refresh.
    if gallery_id:
        await emit_safe(EventType.GALLERY_UPDATED, resource_type="gallery", resource_id=gallery_id)

    logger.info("[download] stopped: %s (kept=%d, gallery_id=%s)", url, kept, gallery_id)
    return {"status": "done", "outcome": "stopped", "downloaded": fetched}


async def download_job(
    ctx: dict,
    url: str,
    source: str = "",
    options: dict | None = None,
    db_job_id: str | None = None,
    total: int | None = None,
) -> dict:
    """Claim durable source capacity before starting any expensive work."""
    logger.debug("[download] admission check url=%s", url)
    from plugins.registry import plugin_registry

    plugin = await plugin_registry.get_handler(url)
    if not plugin:
        plugin = plugin_registry.get_fallback()
    if not plugin:
        err = "No plugin can handle this URL"
        logger.error("[download] %s", err)
        changed = await _set_job_status(db_job_id, "failed", err, required_current_status="queued")
        if changed:
            await _set_subscription_result(db_job_id, "failed", err)
        return {"status": "failed", "error": err}

    from core.site_config import site_config_service

    source_id = plugin.meta.source_id
    admission_key = plugin.meta.semaphore_key or source_id
    site_source_id = source_id
    if source_id == "gallery_dl":
        from plugins.builtin.gallery_dl._sites import get_site_by_domain

        domain = (urlparse(url).hostname or "unknown").removeprefix("www.")
        site_source_id = get_site_by_domain(domain).source_id
        dl_params = await site_config_service.get_effective_download_params(site_source_id)
        if admission_key == "gallery_dl":
            admission_key = admission_key_for("gallery_dl", url)
    else:
        dl_params = await site_config_service.get_effective_download_params(source_id)

    if not db_job_id:
        return await _run_download_job(
            ctx, url, source, options, db_job_id, total, plugin=plugin, dl_params=dl_params, admission_token=None
        )

    from core.database import AsyncSessionLocal
    from services.egress_persona import claim_download_slot

    async with AsyncSessionLocal() as session:
        decision = await claim_download_slot(
            session,
            job_id=db_job_id,
            base_key=admission_key,
            site_source_id=site_source_id,
            capacity=dl_params.concurrency,
            admission=DownloadAdmission(session),
        )
    claim = decision.claim
    admission_key = decision.key
    if not claim.acquired:
        # A token-less result with no queue position means the durable row is
        # no longer queued (cancelled, paused, terminal, or a duplicate active
        # delivery). Never schedule or mutate it from this stale attempt.
        if claim.queue_position is None:
            return {"status": "ignored"}
        base_progress = {} if total is None else {"total": total}
        await _set_job_progress(
            db_job_id,
            {
                **base_progress,
                "status_text": "Waiting for download slot...",
                "wait_reason": "persona_cooldown" if decision.personas_cooling else "source_slot",
                "semaphore_key": admission_key,
                "queue_position": claim.queue_position,
            },
        )
        await _enqueue_admission_redelivery(
            job_id=db_job_id,
            url=url,
            source=source,
            options=options,
            total=total,
            delay_seconds=60 if decision.personas_cooling else 5,
        )
        return {"status": "queued", "queue_position": claim.queue_position}

    try:
        running_confirmed = await _set_job_status(db_job_id, "running", required_current_status="running")
        if not running_confirmed:
            # Cancel/pause may win immediately after claim commits. Do not let
            # this execution touch credentials, disk, metadata, importer, or
            # the source plugin after durable state rejects the running guard.
            return {"status": "ignored"}
        return await _run_download_job(
            ctx,
            url,
            source,
            options,
            db_job_id,
            total,
            plugin=plugin,
            dl_params=dl_params,
            admission_token=claim.token,
            persona_id=claim.persona_id if decision.persona_mode else None,
            site_source_id=site_source_id,
        )
    finally:
        released = False
        try:
            async with AsyncSessionLocal() as session:
                released = await DownloadAdmission(session).release(db_job_id, claim.token)
        except Exception as exc:
            logger.error("[download] failed to release admission token for %s: %s", db_job_id, exc)
        if released:
            await _wake_next_admission(admission_key)


async def _end_job(db_job_id: str | None, outcome: Outcome, importer=None) -> dict:
    """The terminal write of a run: importer release, job status, subscription result.

    Every ending of ``_run_download_job`` goes through here except two that
    own their write: a user stop (``_finish_stopped``, which claims the job by a
    conditional UPDATE) and a subscription halt (``halt_subscription_for_job``).
    """
    if outcome.release == "cleanup":
        await importer.cleanup()
    elif outcome.release == "abort":
        await importer.abort()
    error_args = () if outcome.error is None else (outcome.error,)
    written = await _set_job_status(db_job_id, outcome.status, *error_args)
    if not written and outcome.status != "cancelled" and await _is_job_cancelled_in_db(db_job_id):
        # A cancel landed after the last guard. It keeps the job; what was already
        # ingested stays, because its archive rows are linked and a rollback would
        # leave pages that no later run fetches again.
        if outcome.subscription:
            await _set_subscription_result(db_job_id, "cancelled")
        return {"status": "cancelled"}
    if outcome.subscription:
        kwargs = {} if outcome.advance_success is None else {"advance_success": outcome.advance_success}
        await _set_subscription_result(db_job_id, outcome.status, *error_args, **kwargs)
    return outcome.response


async def _fail_before_start(db_job_id: str | None, err: str) -> dict:
    """End a job that a gate refused to start; the subscription is left as it was."""
    logger.error("[download] %s", err)
    return await _end_job(db_job_id, failed_outcome(err, release=None, subscription=False))


@dataclass(frozen=True)
class _PreparedRun:
    credentials: dict | str | None
    credential_accounts: dict[str, str]
    persona_identity: object | None
    target_dir: Path


async def _prepare_run(
    ctx: dict,
    url: str,
    plugin,
    db_job_id: str | None,
    persona_id: int | None,
    site_source_id: str | None,
) -> _PreparedRun | dict:
    """Credentials, output directory and the gates; a dict is the result of a job that may not start."""
    from plugins.registry import plugin_registry

    # ── 2. Load credentials (unified) ───────────────────────────────
    credentials, credential_accounts = await _load_credentials(plugin)

    # ADR 0022: a persona job swaps the site's active account for its bound one
    # (or none); credential_accounts then feeds the cookie writeback below.
    persona_identity = None
    if persona_id is not None and site_source_id:
        from services.egress_persona import PersonaUnavailable, prepare_persona_run

        try:
            persona_identity, credentials, credential_accounts = await prepare_persona_run(
                persona_id, site_source_id, credentials, credential_accounts
            )
        except PersonaUnavailable as exc:
            return await _fail_before_start(db_job_id, str(exc))

    # ── 3. Output directory ─────────────────────────────────────────
    downloader = plugin_registry.get_downloader(plugin.meta.source_id)
    if downloader:
        target_dir = downloader.resolve_output_dir(url, Path(settings.data_gallery_path), db_job_id)
    else:
        target_dir = Path(settings.data_gallery_path) / (db_job_id or "local_test")

    # ── 4. Credential gate ──────────────────────────────────────────
    if downloader and downloader.requires_credentials() and not credentials:
        return await _fail_before_start(
            db_job_id, f"{plugin.meta.name} credentials not configured. Go to Credentials to set up."
        )

    # ── 4b. Disk space pre-flight ─────────────────────────────────────
    # Fast path: check the Redis flag set by disk_monitor_job (no syscall).
    # Fall back to a direct check if the flag was never set (e.g. first boot).
    disk_low_val = await ctx["redis"].get(DISK_LOW_KEY)
    if disk_low_val is not None:
        _free = disk_low_val.decode() if isinstance(disk_low_val, bytes) else disk_low_val
        disk_ok, free_gb = False, float(_free)
    else:
        disk_ok, free_gb = check_disk_space("/data", settings.disk_min_free_gb)

    if not disk_ok:
        response = await _fail_before_start(
            db_job_id, f"Insufficient disk space: {free_gb:.1f} GB free, {settings.disk_min_free_gb} GB required"
        )
        await emit_safe(EventType.SYSTEM_DISK_LOW, free_gb=free_gb)
        return response

    return _PreparedRun(credentials, credential_accounts, persona_identity, target_dir)


async def _build_importer(db_job_id: str | None, url: str, plugin, state: JobState):
    """The progressive importer of this run, attached to the job's gallery if it has one."""
    from worker.progressive import ProgressiveImporter

    # Use filename-based page numbering for plugins with parallel downloads
    importer = ProgressiveImporter(
        db_job_id,
        state.import_user_id,
        page_num_from_filename=plugin.meta.concurrency > 1,
        # Only a repair may bring purged images back.
        include_excluded=bool((state.mode_options or {}).get("include_excluded")) and state.mode == REPAIR,
    )
    importer.source_url = url
    if state.mode == REPAIR and plugin.meta.source_id == "gallery_dl" and db_job_id:
        # The repair reads and writes a per-job shadow of the real archive table;
        # the importer merges it back when the run is kept (source.py creates it).
        try:
            from plugins.builtin.gallery_dl._archive import repair_archive_tables

            importer.repair_archive = repair_archive_tables(url, db_job_id)
        except Exception as exc:
            logger.warning("[download] could not resolve repair archive tables for %s: %s", url, exc)
    if isinstance(state.existing_gallery_id, int):
        attached = await importer.attach_existing_gallery(state.existing_gallery_id)
        if not attached:
            logger.warning(
                "[download] persisted gallery_id=%s no longer exists; resolving gallery identity again",
                state.existing_gallery_id,
            )
    return importer


async def _publish_gallery(db_job_id: str | None, importer, base_progress: dict) -> None:
    await _set_job_progress(
        db_job_id,
        {
            **base_progress,
            "title": importer.title,
            "gallery_id": importer.gallery_id,
            "status_text": f"Downloading: {importer.title}",
        },
    )


async def _resolve_metadata(
    plugin, url: str, credentials, importer, db_job_id: str | None, base_progress: dict
) -> None:
    """Pre-download metadata (native plugins): create the gallery before the first file."""
    try:
        import_data = await plugin.resolve_metadata(url, credentials)
        if import_data:
            await importer.ensure_gallery_from_import_data(import_data)
            await _publish_gallery(db_job_id, importer, base_progress)
    except Exception as exc:
        logger.warning("[download] resolve_metadata failed (non-fatal): %s", exc)


def _make_on_file(importer, plugin, url: str, target_dir: Path, db_job_id: str | None, base_progress: dict):
    """Unified on_file callback (ALL sources): the first file creates the gallery."""
    _gallery_create_lock = asyncio.Lock()

    async def on_file(file_path: Path, sha256: str | None = None):
        if file_path.suffix.lower() not in _MEDIA_EXTS:
            return
        # Serialize gallery creation to avoid race with concurrent downloads
        if not importer.gallery_id:
            async with _gallery_create_lock:
                if not importer.gallery_id:  # double-check after acquiring lock
                    meta_path = Path(str(file_path) + ".json")
                    raw: dict | None = None
                    if meta_path.exists():
                        try:
                            raw = json.loads(meta_path.read_text(encoding="utf-8"))
                        except Exception as exc:
                            logger.warning("[download] failed to parse metadata: %s", exc)
                    identity = None
                    if plugin.meta.source_id == "gallery_dl":
                        from plugins.builtin.gallery_dl._identity import resolve_url_identity

                        identity = resolve_url_identity(url)
                    try:
                        if identity is not None:
                            await importer.ensure_gallery_from_identity(identity, raw, target_dir)
                        elif raw is not None:
                            await importer.ensure_gallery(raw, target_dir)
                    except Exception as exc:
                        logger.warning("[download] failed to create gallery from metadata: %s", exc)
                    if not importer.gallery_id:
                        try:
                            await importer.ensure_gallery_from_url(url, target_dir)
                        except Exception as exc:
                            logger.warning("[download] failed to create gallery from URL: %s", exc)
                            return
                    if importer.gallery_id:
                        await _publish_gallery(db_job_id, importer, base_progress)
        await importer.import_file(file_path, sha256=sha256)

    return on_file


def _make_cancel_check(redis, db_job_id: str | None):
    cancel_key = f"download:cancel:{db_job_id}" if db_job_id else None

    async def cancel_check() -> bool:
        if not cancel_key:
            return False
        try:
            val = await redis.get(cancel_key)
            return val is not None
        except Exception:
            return False

    return cancel_check


def _make_pid_callback(redis, pid_key: str | None):
    async def pid_callback(pid: int) -> None:
        if pid_key:
            try:
                await redis.set(pid_key, pid, ex=3600)
            except Exception as exc:
                logger.warning("[download] failed to store PID in Redis: %s", exc)

    return pid_callback


async def _execute_plugin(
    *,
    plugin,
    url: str,
    prepared: _PreparedRun,
    db_job_id: str | None,
    admission_token: uuid.UUID | None,
    build_options,
    callbacks: dict,
    importer,
    stop_and_keep,
    redis,
    pid_key: str | None,
) -> tuple[object, dict | None]:
    """Run the plugin. Returns ``(result, None)``, or ``(None, response)`` when it raised."""
    credentials = prepared.credentials
    try:

        async def _sem_heartbeat() -> bool:
            """Return whether this execution still owns its database fence."""
            if not db_job_id or admission_token is None:
                return True
            alive = await _admission_token_valid(db_job_id, admission_token)
            if not alive:
                logger.warning("[download] admission token lost for %s", db_job_id)
            return alive

        opts = build_options(_sem_heartbeat)
        result = await plugin.download(
            url=url,
            dest_dir=prepared.target_dir,
            credentials=credentials,
            options=opts,
            **callbacks,
        )
        # N8: cookie writeback (updated cookies → encrypted DB)
        if db_job_id and result.status in ("done", "partial"):
            try:
                await _writeback_cookies(credentials, db_job_id, prepared.credential_accounts)
            except Exception as exc:
                logger.warning("[download] cookie writeback failed: %s", exc)
        return result, None
    except Exception as exc:
        err = f"Download failed: {exc}"
        logger.error("[download] %s", err, exc_info=True)
        # The user stopped the job and the plugin then failed (or was torn down):
        # the stop still wins, and what was fetched is kept.
        if await _stop_intent(db_job_id) == "stop":
            return None, await stop_and_keep(None)
        return None, await _end_job(db_job_id, failed_outcome(err), importer)
    finally:
        if pid_key:
            try:
                await redis.delete(pid_key)
            except Exception:
                pass
        # Fallback config cleanup (in case source.py missed it)
        config_path = Path(f"/app/config/gallery-dl-{db_job_id}.json") if db_job_id else None
        if config_path:
            config_path.unlink(missing_ok=True)


async def _end_before_postprocessing(
    result, *, url: str, db_job_id: str | None, importer, cancel_check, stop_and_keep
) -> dict | None:
    """Stop / cancel / halt / failure guards on the plugin result; None lets the run be post-processed."""
    # A stop keeps the run whatever the plugin reported: the process was killed
    # (cancelled), or died/timed out at the same moment (failed/partial, A9). A
    # run that finished (`done`) before the stop landed is simply finished (A1).
    if result.status != "done" and await _stop_intent(db_job_id) == "stop":
        return await stop_and_keep(result)

    if result.status == "cancelled":
        # The Redis flag that ended the process is only a signal: re-read the
        # durable intent before throwing the run away.
        if await _stop_intent(db_job_id) == "stop":
            return await stop_and_keep(result)
        return await _end_job(db_job_id, cancelled_outcome(), importer)

    if result.status == "failed" and getattr(result, "halt", None) and db_job_id:
        if await halt_subscription_for_job(db_job_id, result.halt, getattr(result, "retry_after", None)):
            await importer.abort()
            logger.warning("[download] %s halted subscription (%s): %s", db_job_id, result.halt, result.error)
            return {"status": "paused", "halt": result.halt}

    if result.status == "failed":
        # Gate on what this run fetched, not on what the gallery holds: a repair
        # that hit the 509 wall before obtaining a byte still reports every page
        # it skipped as `downloaded`, and demoting that to "partial" would hide a
        # run worth retrying behind a status that reads like progress.
        if _run_fetched_count(result) > 0 and importer.gallery_id:
            logger.warning(
                "[download] treating failed download as partial (fetched=%d of downloaded=%d): %s",
                _run_fetched_count(result),
                result.downloaded,
                result.error,
            )
        else:
            return await _end_job(db_job_id, failed_outcome(result.error or "Download failed"), importer)

    if await cancel_check():
        # The stop flag shares the key with cancel. A stop landing after the plugin
        # finished changes nothing (A1); otherwise it keeps the run.
        intent = await _stop_intent(db_job_id)
        if intent == "stop" and result.status != "done":
            return await stop_and_keep(result)
        if intent != "stop":
            response = await _end_job(db_job_id, cancelled_outcome(), importer)
            logger.info("[download] cancelled (post-download guard): %s", url)
            return response

    return None


async def _drop_corrupt_pages(result, target_dir: Path) -> list[int]:
    """Image validation; returns the plugin's failed pages plus the removed ones."""
    corrupt_pages: list[int] = []
    if target_dir.exists():
        # Walk + magic check + unlink hit NFS per file: keep them off the loop.
        for name, page_num in await asyncio.to_thread(_remove_corrupt_images, target_dir):
            corrupt_pages.append(page_num)
            logger.warning("[download] corrupt image removed: %s", name)

    return sorted(set(getattr(result, "failed_pages", []) + corrupt_pages))


async def _ingest_run(
    ctx: dict,
    result,
    *,
    url: str,
    db_job_id: str | None,
    import_user_id: int | None,
    importer,
    target_dir: Path,
    all_failed: list[int],
    final_progress: dict,
) -> None:
    """Commit the run's files to the library. Raises if they could not be."""
    if target_dir.exists() and result.downloaded > 0:
        if importer.gallery_id:
            gallery_id = await importer.finalize(
                target_dir, partial=bool(all_failed) or result.status in ("failed", "partial")
            )
            logger.info("[download] progressive import finalized: gallery_id=%s", gallery_id)
            # HR-002: record per-file import failures in the structured
            # progress payload so a "done" job that silently dropped
            # files is visible, not just logged.
            import_failures, import_success_count = _import_outcome(importer)
            if import_failures:
                final_progress["import_failures"] = {
                    "count": len(import_failures),
                    "success": import_success_count,
                    "details": list(import_failures[:10]),
                }
                await _set_job_progress(db_job_id, final_progress)
        else:
            # Safety fallback: no progressive import occurred (should be
            # rare). Complete it in this orchestration step so the DB job
            # cannot become "done" before ingest has committed.
            from worker.importer import import_job

            import_result = await import_job(
                ctx,
                path=str(target_dir),
                db_job_id=db_job_id,
                user_id=import_user_id,
                source_url=url,
            )
            if import_result.get("status") != "done":
                raise RuntimeError(import_result.get("error") or "Fallback import failed")
    elif result.downloaded == 0:
        logger.info("[download] no new files downloaded (all skipped by archive), skipping import: %s", url)


async def _post_process(
    ctx: dict,
    result,
    *,
    url: str,
    source_id: str,
    db_job_id: str | None,
    import_user_id: int | None,
    importer,
    target_dir: Path,
    started_at: datetime,
    base_progress: dict,
    diagnostic_ctx: dict,
    stop_and_keep,
) -> dict:
    """Validate, publish the final progress, finalize the gallery and write the verdict."""
    try:
        # ── 13. Image validation ────────────────────────────────────────
        all_failed = await _drop_corrupt_pages(result, target_dir)

        # ── 14. Final progress update ───────────────────────────────────
        skipped_total = diagnostic_ctx.get("skipped", 0)
        saved_gallery = None
        if is_already_saved(result.downloaded, skipped_total, all_failed) and not importer.gallery_id:
            saved_gallery = await _link_already_saved_gallery(db_job_id, url, source_id)
        final_progress = build_final_progress(
            result,
            importer=importer,
            base_progress=base_progress,
            started_at=started_at,
            diagnostic_ctx=diagnostic_ctx,
            all_failed=all_failed,
            saved_gallery=saved_gallery,
        )
        await _set_job_progress(db_job_id, final_progress)

        # ── 15. Finalize ────────────────────────────────────────────────
        # Last-chance cancel check against the authoritative DB status,
        # immediately before mutating the gallery. This closes the race
        # where the Redis cancel flag was evicted (allkeys-lru) or set
        # after the earlier post-download guards already passed (HR-005).
        if await _is_job_cancelled_in_db(db_job_id):
            if await _stop_intent(db_job_id) == "stop":
                return await stop_and_keep(result)
            response = await _end_job(db_job_id, cancelled_outcome(), importer)
            logger.info("[download] cancelled (pre-finalize DB guard): %s", url)
            return response

        await _ingest_run(
            ctx,
            result,
            url=url,
            db_job_id=db_job_id,
            import_user_id=import_user_id,
            importer=importer,
            target_dir=target_dir,
            all_failed=all_failed,
            final_progress=final_progress,
        )

        import_failures, import_success_count = _import_outcome(importer)
        verdict = decide_verdict(
            result,
            all_failed=all_failed,
            skipped_total=skipped_total,
            import_status=importer.download_status,
            import_failures=import_failures,
            import_success_count=import_success_count,
        )
        response = await _end_job(db_job_id, verdict)
        if response["status"] == "cancelled":
            logger.info("[download] cancelled during finalize, ingested files kept: %s", url)
        elif verdict.status == "failed":
            logger.error("[download] all imported files failed: %s failures=%d", url, len(import_failures))
        elif verdict.status == "partial":
            logger.warning(
                "[download] partial: downloaded=%d failed_pages=%s error=%s",
                result.downloaded,
                all_failed or [],
                result.error,
            )
        else:
            if not verdict.advance_success:
                logger.info(
                    "[download] 0/0 run not advancing last_success_at: %s "
                    "(date-after may have filtered all items, or extractor returned empty)",
                    url,
                )
            logger.info("[download] done: %s (downloaded=%d)", url, result.downloaded)
        return response

    except Exception as exc:
        # Guard: post-download steps (validation, finalize, status update) must never leave
        # a job stuck in 'running'. Downloaded bytes are not the same as a
        # committed gallery: post-processing failure is partial, never done.
        logger.error("[download] post-download steps failed: %s", exc, exc_info=True)
        return await _end_job(db_job_id, postprocess_failure_outcome(result, exc))


async def _run_download_job(
    ctx: dict,
    url: str,
    source: str = "",
    options: dict | None = None,
    db_job_id: str | None = None,
    total: int | None = None,
    *,
    plugin,
    dl_params,
    admission_token: uuid.UUID | None,
    persona_id: int | None = None,
    site_source_id: str | None = None,
) -> dict:
    """Download a gallery via the plugin registry — unified progressive import.

    Phases: prepare (gates) -> load job and importer -> stop/pause gates ->
    run the plugin -> guards on its result -> post-process and verdict.
    """
    logger.info("[download] url=%s", url)

    started_at = datetime.now(UTC)

    prepared = await _prepare_run(ctx, url, plugin, db_job_id, persona_id, site_source_id)
    if isinstance(prepared, dict):
        return prepared
    persona_identity = prepared.persona_identity
    target_dir = prepared.target_dir

    _base_progress: dict = {} if total is None else {"total": total}

    # ── 6. Progressive Importer (ALL sources) ───────────────────────
    state = await load_job_state(db_job_id, options)
    importer = await _build_importer(db_job_id, url, plugin, state)

    # ── 7. Pre-download metadata (native plugins) ──────────────────
    if hasattr(plugin, "resolve_metadata") and not state.stop_already_requested:
        await _resolve_metadata(plugin, url, prepared.credentials, importer, db_job_id, _base_progress)

    # ── 8-10. Plugin callbacks ──────────────────────────────────────
    # Mutable containers so the callbacks can observe updates made by the plugin.
    timing_ctx: dict = {"semaphore_wait_ms": 0}
    diagnostic_ctx: dict = {}
    redis = ctx["redis"]
    pid_key = f"download:pid:{db_job_id}" if db_job_id else None
    cancel_check = _make_cancel_check(redis, db_job_id)
    on_file = _make_on_file(importer, plugin, url, target_dir, db_job_id, _base_progress)
    callbacks = {
        "on_progress": make_progress_callback(
            db_job_id=db_job_id,
            set_progress=_set_job_progress,
            importer=importer,
            base_progress=_base_progress,
            started_at=started_at,
            diagnostic_ctx=diagnostic_ctx,
            timing_ctx=timing_ctx,
            inactivity_timeout=dl_params.inactivity_timeout,
        ),
        "cancel_check": cancel_check,
        "pid_callback": _make_pid_callback(redis, pid_key),
        "pause_check": make_pause_check(redis, f"download:pause:{db_job_id}" if db_job_id else None),
        "on_file": on_file,
    }

    async def _stop_and_keep(run_result, *, before_start: bool = False) -> dict:
        return await _finish_stopped(
            importer=importer,
            target_dir=target_dir,
            url=url,
            plugin=plugin,
            on_file=on_file,
            db_job_id=db_job_id,
            mode=state.mode,
            started_at=started_at,
            # A stop before this execution started keeps an earlier run's start,
            # or none at all for a job that never ran (the boundary stays put).
            boundary=state.previous_run_start if before_start else started_at,
            credentials=prepared.credentials,
            credential_accounts=prepared.credential_accounts,
            result=run_result,
        )

    # ── 11. Execute download ────────────────────────────────────────
    # A stop that arrived before the job started: nothing to download, only the
    # keep path (leftover staging from an earlier attempt, archive rows, boundary).
    # Ahead of the pause gate, or a paused job would sit there with its stop unserved.
    if state.stop_already_requested:
        logger.info("[download] stop requested before start: %s", db_job_id)
        return await _stop_and_keep(None, before_start=True)

    # ── Pre-download pause gate (for keep_paused recovery) ─────────
    if db_job_id:
        pause_val = await redis.get(f"download:pause:{db_job_id}")
        if pause_val is not None:
            await _set_job_status(db_job_id, "paused")
            logger.info("[download] pre-download pause gate: job %s is paused, skipping", db_job_id)
            return {"status": "paused"}

    # skip_pages is read when the options are built, inside the plugin's error handling.
    def _build_options(sem_heartbeat) -> dict:
        return build_plugin_options(
            options,
            db_job_id=db_job_id,
            sem_heartbeat=sem_heartbeat,
            inactivity_timeout=dl_params.inactivity_timeout,
            timing_ctx=timing_ctx,
            diagnostic_ctx=diagnostic_ctx,
            persona_identity=persona_identity,
            mode=state.mode,
            skip_pages=importer.existing_page_nums,
        )

    result, response = await _execute_plugin(
        plugin=plugin,
        url=url,
        prepared=prepared,
        db_job_id=db_job_id,
        admission_token=admission_token,
        build_options=_build_options,
        callbacks=callbacks,
        importer=importer,
        stop_and_keep=_stop_and_keep,
        redis=redis,
        pid_key=pid_key,
    )
    if response is not None:
        return response

    # Outside the plugin's try: a cooldown failure must not turn a partial result into failed.
    if persona_identity is not None and result.status in ("failed", "partial"):
        from services.egress_persona import mark_persona_cooldown, throttle_signal

        signal = throttle_signal(diagnostic_ctx)
        if signal:
            await mark_persona_cooldown(persona_identity.persona_id, site_source_id, signal)

    # ── 12. Post-download: stop / cancel guards ─────────────────────
    response = await _end_before_postprocessing(
        result,
        url=url,
        db_job_id=db_job_id,
        importer=importer,
        cancel_check=cancel_check,
        stop_and_keep=_stop_and_keep,
    )
    if response is not None:
        return response

    return await _post_process(
        ctx,
        result,
        url=url,
        source_id=plugin.meta.source_id,
        db_job_id=db_job_id,
        import_user_id=state.import_user_id,
        importer=importer,
        target_dir=target_dir,
        started_at=started_at,
        base_progress=_base_progress,
        diagnostic_ctx=diagnostic_ctx,
        stop_and_keep=_stop_and_keep,
    )
