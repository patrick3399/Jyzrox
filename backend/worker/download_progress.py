"""Progress payloads of a download run: the live snapshots and the final one."""

from datetime import UTC, datetime


def _build_status_text(
    downloaded: int,
    total_pages: int,
    gdl_state: str,
    current_file: str | None,
    skipped: int,
    gdl_state_seconds: float | None,
) -> str:
    if gdl_state == "sleeping" and gdl_state_seconds:
        return f"Rate-limit cooldown: {gdl_state_seconds:.0f}s"
    if gdl_state == "rate_limited":
        cd = f" ({gdl_state_seconds:.0f}s)" if gdl_state_seconds else ""
        return f"Hit rate limit (429), waiting{cd}..."
    if gdl_state == "retrying":
        return "Server error — gallery-dl retrying..."
    if gdl_state == "paused":
        return "Paused"
    if gdl_state == "cancelled":
        return "Cancelling..."
    if current_file:
        tail = f" ({downloaded}/{total_pages})" if total_pages > 0 else f" ({downloaded})"
        return f"Downloading {current_file}{tail}"
    if skipped > 0 and downloaded == 0:
        # Re-download / subscription-up-to-date case: gallery-dl is hitting the archive.
        # Old images deleted by the user but archive entry still present also lands here.
        return f"Checking archive ({skipped} already saved)"
    if total_pages > 0:
        return f"Downloading... ({downloaded}/{total_pages})"
    return "Downloading..."


def _add_importer_facts(progress: dict, importer) -> None:
    # Progressive importer skip counters (different from gallery-dl's
    # archive skips — these fire post-download for excluded/duplicate/invalid).
    importer_skip = {
        "duplicate": importer.skipped_duplicate_count,
        "excluded": importer.skipped_excluded_count,
        "invalid": importer.skipped_invalid_count,
    }
    if any(importer_skip.values()):
        progress["import_skipped"] = importer_skip
    if importer.title:
        progress["title"] = importer.title
    if importer.gallery_id:
        progress["gallery_id"] = importer.gallery_id


def make_progress_callback(
    *,
    db_job_id: str | None,
    set_progress,
    importer,
    base_progress: dict,
    started_at: datetime,
    diagnostic_ctx: dict,
    timing_ctx: dict,
    inactivity_timeout: int,
):
    """The ``on_progress`` callback handed to the plugin; it reads the live contexts on each call."""

    async def on_progress(downloaded: int, total_pages: int) -> None:
        elapsed = (datetime.now(UTC) - started_at).total_seconds()
        speed = round(downloaded / elapsed, 3) if elapsed > 0 else 0
        gdl_state = diagnostic_ctx.get("gdl_state", "downloading")
        current_file = diagnostic_ctx.get("current_file")
        current_file_page = diagnostic_ctx.get("current_file_page")
        skipped = diagnostic_ctx.get("skipped", 0)
        gdl_state_seconds = diagnostic_ctx.get("gdl_state_seconds")
        recent_log = diagnostic_ctx.get("recent_log") or []
        progress: dict = {
            **base_progress,
            **({"total": total_pages} if total_pages > 0 else {}),
            "downloaded": downloaded,
            "skipped": skipped,
            "started_at": started_at.isoformat(),
            "last_update_at": datetime.now(UTC).isoformat(),
            "speed": speed,
            "status_text": _build_status_text(
                downloaded, total_pages, gdl_state, current_file, skipped, gdl_state_seconds
            ),
            "gdl_state": gdl_state,
        }
        if current_file:
            progress["current_file"] = current_file
        if current_file_page is not None:
            progress["current_file_page"] = current_file_page
        if gdl_state_seconds is not None:
            progress["gdl_state_seconds"] = gdl_state_seconds
        if recent_log:
            progress["recent_log"] = list(recent_log)
        if diagnostic_ctx.get("source_summary"):
            progress["source_summary"] = dict(diagnostic_ctx["source_summary"])
        _add_importer_facts(progress, importer)
        timing = {
            "semaphore_wait_ms": timing_ctx.get("semaphore_wait_ms", 0),
            "total_pause_ms": timing_ctx.get("total_pause_ms", 0),
            "avg_page_ms": round(elapsed * 1000 / downloaded) if downloaded > 0 else 0,
            "last_page_ms": timing_ctx.get("last_page_ms", 0),
            "idle_ms": timing_ctx.get("idle_ms", 0),
            "idle_timeout_ms": inactivity_timeout * 1000,
            "started_at": started_at.isoformat(),
            "elapsed_ms": round(elapsed * 1000),
        }
        progress["timing"] = timing
        await set_progress(db_job_id, progress)

    return on_progress


def is_already_saved(downloaded: int, skipped_total: int, all_failed: list[int]) -> bool:
    """Whether the run only confirmed what is already stored."""
    return downloaded == 0 and skipped_total > 0 and not all_failed


def build_final_progress(
    result,
    *,
    importer,
    base_progress: dict,
    started_at: datetime,
    diagnostic_ctx: dict,
    all_failed: list[int],
    saved_gallery: dict | None,
) -> dict:
    """The snapshot published once the plugin is done, before the gallery is finalized."""
    elapsed = (datetime.now(UTC) - started_at).total_seconds()
    speed = round(result.downloaded / elapsed, 3) if elapsed > 0 else 0
    skipped_total = diagnostic_ctx.get("skipped", 0)
    if all_failed:
        final_status_text = f"Partial — {len(all_failed)} pages failed"
    elif result.downloaded == 0 and skipped_total > 0:
        # Subscription up-to-date / re-download where everything was already in archive
        final_status_text = f"Up to date — {skipped_total} already saved"
    elif skipped_total > 0:
        # Mixed run: subscription found new items + skipped existing ones
        final_status_text = f"Complete — {result.downloaded} new, {skipped_total} already saved"
    else:
        final_status_text = "Complete"
    final_progress = {
        **base_progress,
        "total": result.total or result.downloaded,
        "downloaded": result.downloaded,
        "skipped": skipped_total,
        "started_at": started_at.isoformat(),
        "last_update_at": datetime.now(UTC).isoformat(),
        "speed": speed,
        "status_text": final_status_text,
        "gdl_state": "done",
    }
    if diagnostic_ctx.get("source_summary"):
        final_progress["source_summary"] = dict(diagnostic_ctx["source_summary"])
    _add_importer_facts(final_progress, importer)
    if is_already_saved(result.downloaded, skipped_total, all_failed):
        # Nothing new was fetched: tell the UI this run only confirmed what
        # is already stored, instead of leaving it to guess from counters.
        final_progress["outcome"] = "already_saved"
        if saved_gallery:
            final_progress["gallery_id"] = saved_gallery["gallery_id"]
            final_progress["title"] = saved_gallery["title"]
            final_progress["existing_pages"] = saved_gallery["pages"]
    if all_failed:
        final_progress["failed_pages"] = all_failed
    return final_progress
