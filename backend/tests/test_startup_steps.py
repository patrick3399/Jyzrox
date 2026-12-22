"""Each boot step on its own: what it does, what it must not touch, how it fails."""

import importlib
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text

from tests import test_startup_sequence as sequence

# The package attribute ``worker.startup`` is the function, so patch the module object.
steps = importlib.import_module("worker.startup")
worker_log = sequence.worker_log


def test_package_attribute_startup_is_the_saq_hook_not_the_submodule():
    """A later import of the submodule must not replace the function SAQ was given."""
    import inspect

    import worker

    assert inspect.iscoroutinefunction(worker.startup)
    assert worker.startup.__module__ == "worker"


async def test_verify_schema_checks_the_database_the_worker_uses():
    from core.config import settings

    with patch("core.schema_guard.assert_db_at_head", AsyncMock()) as guard:
        await steps.verify_schema({})

    guard.assert_awaited_once_with(settings.gdl_archive_dsn)


async def test_report_previous_run_reports_before_writing_the_new_marker():
    """Writing the marker first would overwrite the only evidence of the unclean exit."""
    calls = []
    redis = object()

    async def detect(r):
        calls.append("detect")
        return {"started_at": "s", "last_sample_at": "l", "last_anon_mb": 1, "last_pct": 2}

    async def emit(event, **kwargs):
        calls.append(event.name)

    async def marker(r):
        calls.append("marker")

    with (
        patch.object(steps, "detect_unclean_exit", detect),
        patch.object(steps, "start_run_marker", marker),
        patch("core.events.emit_safe", emit),
    ):
        await steps.report_previous_run({"redis": redis})

    assert calls == ["detect", "SYSTEM_WORKER_UNCLEAN_EXIT", "marker"]


async def test_report_previous_run_stays_silent_after_a_clean_shutdown():
    with (
        patch.object(steps, "detect_unclean_exit", AsyncMock(return_value=None)),
        patch.object(steps, "start_run_marker", AsyncMock()) as marker,
        patch("core.events.emit_safe", AsyncMock()) as emit,
    ):
        await steps.report_previous_run({"redis": object()})

    emit.assert_not_awaited()
    marker.assert_awaited_once()


async def test_migrate_legacy_queue_reroutes_jobs_and_drops_the_old_queue(worker_log):
    good = b"saq:job:default:one"
    bad = b"saq:job:default:broken"
    gone = b"saq:job:default:expired"
    redis = AsyncMock()
    redis.llen.return_value = 3
    redis.lrange.return_value = [good, bad, gone]
    redis.get.side_effect = lambda key: {
        good.decode(): json.dumps({"function": "thumbnail_job"}),
        bad.decode(): "{not json",
    }.get(key)

    await steps.migrate_legacy_queue({"redis": redis})

    (new_key, payload), _ = redis.set.await_args
    target = json.loads(payload)["queue"]
    assert new_key == f"saq:job:{target}:one"
    redis.rpush.assert_awaited_once_with(f"saq:{target}:queued", new_key)
    assert [c.args[0] for c in redis.delete.await_args_list] == [good.decode(), "saq:default:queued"]
    assert "Migrated 1 / 3 jobs from 'default' queue" in "\n".join(r.getMessage() for r in worker_log)
    assert "Could not migrate job saq:job:default:broken" in "\n".join(r.getMessage() for r in worker_log)


async def test_migrate_legacy_queue_does_nothing_when_the_old_queue_is_empty():
    redis = AsyncMock()
    redis.llen.return_value = 0

    await steps.migrate_legacy_queue({"redis": redis})

    redis.lrange.assert_not_awaited()
    redis.delete.assert_not_awaited()


async def test_load_adaptive_logs_only_when_states_were_loaded(worker_log):
    with patch("core.adaptive.adaptive_engine.load_all_from_db", AsyncMock(return_value=4)):
        await steps.load_adaptive({})

    assert "Loaded 4 adaptive states from DB" in "\n".join(r.getMessage() for r in worker_log)


async def test_prepare_gallery_dl_still_starts_background_tasks_when_the_venv_fails():
    ctx = {}
    with (
        patch.object(steps, "ensure_venv", AsyncMock(side_effect=RuntimeError("no venv"))),
        patch.object(steps, "image_sync_loop", AsyncMock()),
        patch("worker.egress_check.run_startup_checks", AsyncMock()),
        patch.object(steps, "_ensure_archive_table_schema", AsyncMock()) as archive,
    ):
        await steps.prepare_gallery_dl(ctx)
        await ctx["_gdl_image_sync_task"]
        await ctx["_egress_check_task"]

    archive.assert_awaited_once()


async def test_clear_process_local_keys_leaves_other_keys_alone():
    """Pause flags and SAQ's own keys outlive the process."""
    keep = ["download:pause:j", "saq:job:interactive:x", "watcher:enabled", "download:semantics"]
    redis = sequence.FakeRedis([], {k: b"1" for k in [*keep, "download:sem:x", "download:pid:j"]})

    await steps.clear_process_local_keys({"redis": redis})

    assert sorted(redis.data) == sorted(keep)


async def test_reset_subscription_groups_only_resets_running_groups(db_session, db_session_factory):
    for name, status in [("t-running", "running"), ("t-paused", "paused")]:
        await db_session.execute(
            text("INSERT INTO subscription_groups (name, status) VALUES (:n, :s)"), {"n": name, "s": status}
        )
    await db_session.commit()

    with patch("core.database.AsyncSessionLocal", db_session_factory):
        await steps.reset_subscription_groups({})

    rows = await db_session.execute(text("SELECT name, status FROM subscription_groups WHERE name LIKE 't-%'"))
    assert dict(rows.all()) == {"t-running": "idle", "t-paused": "paused"}
    await db_session.execute(text("DELETE FROM subscription_groups WHERE name LIKE 't-%'"))
    await db_session.commit()


@pytest.mark.parametrize(
    ("step", "target"),
    [
        ("release_admission_tokens", "recover_stale_tokens"),
        ("sweep_repair_archives", "_sweep_orphan_repair_archives"),
        ("settle_downloading_galleries", "_settle_orphan_downloading_galleries"),
    ],
)
async def test_repair_step_says_nothing_when_there_was_nothing_to_repair(worker_log, step, target):
    nothing = AsyncMock(return_value=0)
    session = MagicMock()
    if target == "recover_stale_tokens":
        patched = patch("services.download_admission.DownloadAdmission.recover_stale_tokens", nothing)
    else:
        patched = patch.object(steps, target, nothing)
    with patched, patch("core.database.AsyncSessionLocal", session):
        await getattr(steps, step)({})

    nothing.assert_awaited_once()
    assert worker_log == []


async def test_requeue_imports_returns_the_count():
    with patch("worker.import_recovery.requeue_orphaned_imports", AsyncMock(return_value={"requeued": 3})):
        assert await steps.requeue_imports({}) == 3


async def test_requeue_imports_returns_zero_when_recovery_fails():
    with patch("worker.import_recovery.requeue_orphaned_imports", AsyncMock(side_effect=OSError("nfs"))):
        assert await steps.requeue_imports({}) == 0


async def test_announce_recovery_sends_strategies_and_counts():
    report = steps.RecoveryReport("mark_failed", "keep_paused", {"running_failed": 2})
    with patch("core.events.emit_safe", AsyncMock()) as emit:
        await steps.announce_recovery({}, report)

    assert emit.await_args.kwargs == {
        "resource_type": "system",
        "running_strategy": "mark_failed",
        "paused_strategy": "keep_paused",
        "running_failed": 2,
    }


class _FakeQueue:
    """The parts of a SAQ queue the release step uses, with SAQ's duplicate rule."""

    def __init__(self, jobs):
        self.jobs = {job.key: job for job in jobs}
        self.finished = []

    def job_key_from_id(self, job_id):
        return job_id.rsplit("|", 1)[1]

    async def job(self, key):
        return self.jobs.get(key)

    async def finish(self, job, status, *, error=None):
        self.finished.append((job.key, status, error))


def _dead_job_context(jobs):
    queue = _FakeQueue(jobs)

    async def lrange(key, *_):
        assert key == "saq:ingest:active"
        return [f"job|{job.key}".encode() for job in jobs] + [b"job|expired"]

    return queue, {"redis": MagicMock(lrange=lrange)}


async def test_import_active_when_worker_was_killed_is_released_but_jobs_of_this_process_are_not():
    """SAQ drops an enqueue whose key is still active, so a killed import could not be requeued for an hour."""
    from types import SimpleNamespace

    from saq.job import Status

    boot = steps._PROCESS_STARTED_MS
    queue, ctx = _dead_job_context(
        [
            SimpleNamespace(key="local-import:82", status=Status.ACTIVE, started=boot - 1),
            SimpleNamespace(key="local-import:83", status=Status.ACTIVE, started=boot + 1),
            SimpleNamespace(key="thumbnail:9", status=Status.COMPLETE, started=boot - 1),
        ]
    )

    with patch("core.queue.get_all_queues", return_value={"ingest": queue}):
        await steps.release_dead_queue_jobs(ctx)

    assert queue.finished == [("local-import:82", Status.ABORTED, "worker process died")]


async def test_release_of_dead_jobs_failing_does_not_stop_the_boot(worker_log):
    ctx = {"redis": MagicMock(lrange=AsyncMock(side_effect=ConnectionError("gone")))}

    with patch("core.queue.get_all_queues", return_value={"ingest": _FakeQueue([])}):
        await steps.release_dead_queue_jobs(ctx)

    assert any("Failed to release jobs" in record.getMessage() for record in worker_log)


def test_dead_jobs_are_released_before_anything_is_requeued():
    import inspect

    import worker

    source = inspect.getsource(worker.startup)
    release = source.index("await release_dead_queue_jobs(")
    assert release < source.index("await recover_download_jobs(")
    assert release < source.index("await requeue_imports(")
