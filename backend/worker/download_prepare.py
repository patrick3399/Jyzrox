"""Inputs of a download run: the persisted job row and the options handed to the plugin."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from services.download_mode import effective_mode
from services.download_stop import run_started_at
from worker.constants import logger


@dataclass(frozen=True)
class JobState:
    """What earlier requests and executions recorded about this job."""

    import_user_id: int | None
    existing_gallery_id: int | None
    mode: str
    mode_options: dict | None
    # A stop requested while the job waited for its slot: it never starts.
    stop_already_requested: bool
    # Start of an earlier execution of this job (None if it never ran): the
    # boundary of a stop that lands before this execution starts.
    previous_run_start: datetime | None


async def load_job_state(db_job_id: str | None, options: dict | None) -> JobState:
    import_user_id = None
    existing_gallery_id = None
    row_mode = None
    row_options = None
    stop_already_requested = False
    previous_run_start = None
    if db_job_id:
        from sqlalchemy.sql import select as sa_select

        from core.database import AsyncSessionLocal
        from db.models import DownloadJob as _DJ

        try:
            async with asyncio.timeout(2):
                async with AsyncSessionLocal() as _sess:
                    _result = await _sess.execute(
                        sa_select(
                            _DJ.user_id, _DJ.gallery_id, _DJ.mode, _DJ.options, _DJ.stop_requested_at, _DJ.progress
                        ).where(_DJ.id == db_job_id)
                    )
                    _row = _result.one_or_none()
                    if _row:
                        import_user_id = _row.user_id
                        existing_gallery_id = _row.gallery_id
                        row_mode = _row.mode
                        row_options = _row.options
                        stop_already_requested = isinstance(_row.stop_requested_at, datetime)
                        previous_run_start = run_started_at(_row.progress if isinstance(_row.progress, dict) else None)
        except Exception as exc:
            # Admission already verified the durable row. Keep this lookup
            # defensive for isolated unit execution and transient read errors.
            # (A stop missed here is still caught by the Redis flag the plugin polls.)
            logger.warning("[download] could not load persisted gallery attachment: %s", exc)

    # The mode was decided when the job was enqueued; rows from before the column
    # existed are mapped from their options (services/download_mode.py).
    mode_options = row_options if isinstance(row_options, dict) else options
    mode = effective_mode(row_mode if isinstance(row_mode, str) else None, mode_options)
    return JobState(
        import_user_id=import_user_id,
        existing_gallery_id=existing_gallery_id,
        mode=mode,
        mode_options=mode_options,
        stop_already_requested=stop_already_requested,
        previous_run_start=previous_run_start,
    )


def build_plugin_options(
    options: dict | None,
    *,
    db_job_id: str | None,
    sem_heartbeat: Callable[[], Awaitable[bool]],
    inactivity_timeout: int,
    timing_ctx: dict,
    diagnostic_ctx: dict,
    persona_identity,
    mode: str,
    skip_pages,
) -> dict:
    """The job's options plus what this execution injects for the plugin."""
    # Inject semaphore heartbeat and config isolation into options
    opts = dict(options or {})
    opts["config_id"] = db_job_id
    opts["sem_heartbeat"] = sem_heartbeat
    opts["inactivity_timeout"] = inactivity_timeout
    opts["timing_ctx"] = timing_ctx
    opts["diagnostic_ctx"] = diagnostic_ctx
    if persona_identity is not None:
        opts["persona"] = persona_identity.network_options()
    opts["job_context"] = (options or {}).get("job_context", "manual")
    opts["mode"] = mode
    # last_completed_at travels through SAQ as ISO string (JSON-safe);
    # source.py expects a datetime, so reify here.
    _lca_raw = (options or {}).get("last_completed_at")
    if isinstance(_lca_raw, str):
        try:
            opts["last_completed_at"] = datetime.fromisoformat(_lca_raw)
        except ValueError:
            logger.warning("[download] invalid last_completed_at isoformat: %r", _lca_raw)
            opts["last_completed_at"] = None
    else:
        opts["last_completed_at"] = _lca_raw
    # Repairing a partial gallery must not re-fetch what it already holds.
    # Only meaningful when this run attached to a pre-existing gallery;
    # plugins that do not address pages by number ignore it.
    if skip_pages:
        opts["skip_pages"] = skip_pages
    return opts
