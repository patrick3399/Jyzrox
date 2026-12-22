"""Every exit of the download run: its writes, their order and the returned SAQ result.

Each test runs the real ``_run_download_job`` with the plugin, the importer and the
writers replaced by recorders, and compares the whole ordered journal.
"""

from contextlib import ExitStack
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.events import EventType
from core.site_config import DownloadParams
from tests._download_stop_support import add_job
from worker.constants import DISK_LOW_KEY


class Run:
    def __init__(self, factory, tmp_path, job):
        self.factory, self.tmp_path, self.job = factory, tmp_path, job
        self.log: list[tuple] = []
        self.progress: list[dict] = []
        self.options: dict = {}
        self.redis_values: dict[str, str] = {}
        self.intents: list = []
        self.db_cancelled = False
        self.credentials = None
        self.requires_credentials = False
        self.files: list[str] = []
        self.result = make_result()
        self.plugin_error: Exception | None = None
        self.persona_id = None
        self.patches: dict = {}
        self.importer = self._importer()

    def rec(self, name, result=None, error=None):
        async def _call(*args, **kwargs):
            self.log.append((name, *args, *([kwargs] if kwargs else [])))
            if error:
                raise error
            return result

        return AsyncMock(side_effect=_call)

    def _importer(self):
        imp = MagicMock()
        imp.gallery_id = 42
        imp.title = "T"
        imp.source = "ehentai"
        imp.skipped_trashed = False
        imp.download_status = None
        imp.existing_page_nums = set()
        imp.import_failures = ()
        imp.import_success_count = 2
        imp.skipped_duplicate_count = imp.skipped_excluded_count = imp.skipped_invalid_count = 0
        imp.has_processed = MagicMock(return_value=False)
        imp.is_known_filename = MagicMock(return_value=False)
        imp.abort = self.rec("abort")
        imp.cleanup = self.rec("cleanup")
        imp.finalize = AsyncMock(side_effect=self._finalize)
        imp.finalize_kept = self.rec("finalize_kept", 42)
        imp.import_file = AsyncMock()
        imp.discard_unlinked_archive_entries = self.rec("discard_archive")
        return imp

    async def _finalize(self, target_dir, *, partial):
        self.log.append(("finalize", partial))
        return 42

    async def _set_progress(self, job_id, progress):
        self.progress.append(progress)
        self.log.append(("progress", progress.get("status_text")))

    async def _intent(self, job_id):
        self.log.append(("intent",))
        return self.intents.pop(0) if self.intents else None

    async def _db_cancel(self, job_id):
        self.log.append(("db_cancel",))
        return self.db_cancelled

    async def _download(self, **kwargs):
        self.log.append(("download",))
        self.options = kwargs["options"]
        self.kwargs = kwargs
        if self.files:
            kwargs["dest_dir"].mkdir(parents=True, exist_ok=True)
        for name in self.files:
            (kwargs["dest_dir"] / name).write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 32)
        if self.plugin_error:
            raise self.plugin_error
        return self.result

    async def go(self):
        from worker.download import _run_download_job

        plugin = MagicMock()
        plugin.meta.source_id = "ehentai"
        plugin.meta.name = "E-Hentai"
        plugin.meta.concurrency = 1
        plugin.meta.needs_all_credentials = False
        del plugin.resolve_metadata
        plugin.download = AsyncMock(side_effect=self._download)
        downloader = MagicMock()
        downloader.requires_credentials = MagicMock(return_value=self.requires_credentials)
        downloader.resolve_output_dir = MagicMock(return_value=self.tmp_path / "out")
        registry = MagicMock()
        registry.get_downloader = MagicMock(return_value=downloader)

        async def _redis_get(key):
            return self.redis_values.get(key)

        redis = AsyncMock()
        redis.get = AsyncMock(side_effect=_redis_get)
        redis.delete = self.rec("redis.delete")

        targets = {
            "plugins.registry.plugin_registry": registry,
            "worker.download.get_credential": AsyncMock(return_value=self.credentials),
            "worker.download._set_job_status": self.rec("status", True),
            "worker.download._set_job_progress": AsyncMock(side_effect=self._set_progress),
            "worker.download._set_subscription_result": self.rec("sub"),
            "worker.download.emit_safe": self.rec("emit"),
            "worker.download._writeback_cookies": self.rec("cookies"),
            "worker.download._stop_intent": self._intent,
            "worker.download._is_job_cancelled_in_db": self._db_cancel,
            "worker.download._link_already_saved_gallery": self.rec("link_saved"),
            "worker.download.claim_stop_finish": self.rec("claim", "claimed"),
            "worker.download.enqueue_finalize_stopped_job": self.rec("enqueue_finalize"),
            "worker.download.halt_subscription_for_job": self.rec("halt", False),
            "worker.download.check_disk_space": MagicMock(return_value=(True, 100.0)),
            "worker.download.settings": MagicMock(data_gallery_path=str(self.tmp_path), disk_min_free_gb=1),
            "core.database.AsyncSessionLocal": self.factory,
            "worker.progressive.ProgressiveImporter": MagicMock(return_value=self.importer),
            "worker.progressive._rmtree_staging_dir": MagicMock(),
            **self.patches,
        }
        with ExitStack() as stack:
            for target, value in targets.items():
                stack.enter_context(patch(target, value))
            return await _run_download_job(
                {"redis": redis},
                self.job.url,
                "ehentai",
                self.job.options,
                str(self.job.id),
                None,
                plugin=plugin,
                dl_params=DownloadParams(),
                admission_token=None,
                persona_id=self.persona_id,
                site_source_id="ehentai",
            )

    @property
    def jid(self):
        return str(self.job.id)

    def steps(self):
        """The journal with the job id argument dropped."""
        return [tuple(a for a in entry if not (isinstance(a, str) and self.jid in a)) for entry in self.log]


def make_result(status="done", downloaded=2, error=None, **extra):
    return SimpleNamespace(
        status=status,
        downloaded=downloaded,
        total=extra.pop("total", downloaded),
        error=error,
        failed_pages=extra.pop("failed_pages", []),
        **extra,
    )


@pytest.fixture
async def run(db_session, db_session_factory, tmp_path):
    job = await add_job(db_session, status="running", mode="download")
    return Run(db_session_factory, tmp_path, job)


PID = ("redis.delete",)
RAN = [("download",), ("cookies", None, {})]


def cancel_flag(run):
    run.redis_values[f"download:cancel:{run.jid}"] = "1"


# ── gates before the download ───────────────────────────────────────────


async def test_missing_credentials_fail_the_job_without_a_subscription_result(run):
    run.requires_credentials = True
    err = "E-Hentai credentials not configured. Go to Credentials to set up."

    assert await run.go() == {"status": "failed", "error": err}
    assert run.steps() == [("status", "failed", err)]


async def test_disk_low_flag_fails_the_job_then_emits(run):
    run.redis_values[DISK_LOW_KEY] = b"0.5"
    err = "Insufficient disk space: 0.5 GB free, 1 GB required"

    assert await run.go() == {"status": "failed", "error": err}
    assert run.steps() == [("status", "failed", err), ("emit", EventType.SYSTEM_DISK_LOW, {"free_gb": 0.5})]


async def test_unavailable_persona_fails_the_job(run):
    from services.egress_persona import PersonaUnavailable

    run.persona_id = 3
    run.patches["services.egress_persona.prepare_persona_run"] = AsyncMock(side_effect=PersonaUnavailable("gone"))

    assert await run.go() == {"status": "failed", "error": "gone"}
    assert run.steps() == [("status", "failed", "gone")]


async def test_pause_flag_before_start_pauses_without_downloading(run):
    run.redis_values[f"download:pause:{run.jid}"] = "1"

    assert await run.go() == {"status": "paused"}
    assert run.steps() == [("status", "paused")]


async def test_stop_recorded_before_start_skips_the_pause_gate_and_keeps(run, db_session):
    run.job.stop_requested_at = datetime(2026, 1, 1)
    await db_session.commit()
    run.redis_values[f"download:pause:{run.jid}"] = "1"

    assert await run.go() == {"status": "done", "outcome": "stopped", "downloaded": 2}
    assert run.steps() == [
        ("claim",),
        ("sub", "stopped", {"boundary": None}),
        ("finalize_kept", run.tmp_path / "out", {"mode": "download"}),
        ("cookies", None, {}),
        ("progress", "Stopped — kept 2"),
        ("emit", EventType.GALLERY_UPDATED, {"resource_type": "gallery", "resource_id": 42}),
    ]


@pytest.mark.parametrize("claim", ["done", "cancelled"])
async def test_stop_claim_lost(run, claim):
    run.result = make_result("cancelled")
    run.intents = ["stop"]
    run.patches["worker.download.claim_stop_finish"] = run.rec("claim", claim)

    assert await run.go() == {"status": claim}
    expected = [("download",), PID, ("intent",), ("claim",)]
    if claim == "cancelled":
        expected += [("cleanup",), ("sub", "cancelled")]
    assert run.steps() == expected


# ── the plugin raised ───────────────────────────────────────────────────


async def test_plugin_exception_aborts_then_fails(run):
    run.plugin_error = RuntimeError("boom")
    err = "Download failed: boom"

    assert await run.go() == {"status": "failed", "error": err}
    assert run.steps() == [
        ("download",),
        ("intent",),
        ("abort",),
        ("status", "failed", err),
        ("sub", "failed", err),
        PID,
    ]


async def test_plugin_exception_with_stop_keeps_before_the_pid_is_removed(run):
    run.plugin_error = RuntimeError("boom")
    run.intents = ["stop"]

    assert await run.go() == {"status": "done", "outcome": "stopped", "downloaded": 2}
    assert [s[0] for s in run.steps()] == [
        "download", "intent", "claim", "sub", "finalize_kept", "cookies", "progress", "emit", "redis.delete",
    ]  # fmt: skip


# ── verdicts on the plugin result, before post-processing ───────────────


@pytest.mark.parametrize("intents", [["stop"], [None, "stop"]])
async def test_cancelled_result_with_stop_intent_keeps(run, intents):
    run.result = make_result("cancelled")
    run.intents = list(intents)

    assert (await run.go())["outcome"] == "stopped"
    names = [s[0] for s in run.steps()]
    assert names[: 3 + len(intents)] == ["download", "redis.delete", *["intent"] * len(intents), "claim"]


async def test_cancelled_result_discards(run):
    run.result = make_result("cancelled")

    assert await run.go() == {"status": "cancelled"}
    assert run.steps() == [
        ("download",), PID, ("intent",), ("intent",), ("cleanup",), ("status", "cancelled"), ("sub", "cancelled"),
    ]  # fmt: skip


async def test_halt_that_pauses_the_subscription_aborts(run):
    run.result = make_result("failed", error="429", halt="rate_limited", retry_after=60)
    run.patches["worker.download.halt_subscription_for_job"] = run.rec("halt", True)

    assert await run.go() == {"status": "paused", "halt": "rate_limited"}
    assert run.steps() == [("download",), PID, ("intent",), ("halt", "rate_limited", 60), ("abort",)]


@pytest.mark.parametrize(("error", "err"), [("wall", "wall"), (None, "Download failed")])
async def test_failed_result_with_nothing_fetched(run, error, err):
    run.result = make_result("failed", downloaded=0, error=error)

    assert await run.go() == {"status": "failed", "error": err}
    assert run.steps() == [
        ("download",),
        PID,
        ("intent",),
        ("abort",),
        ("status", "failed", err),
        ("sub", "failed", err),
    ]


async def test_redis_cancel_flag_after_a_done_run_discards(run):
    cancel_flag(run)

    assert await run.go() == {"status": "cancelled"}
    assert run.steps() == [*RAN, PID, ("intent",), ("cleanup",), ("status", "cancelled"), ("sub", "cancelled")]


async def test_redis_cancel_flag_with_stop_after_a_done_run_finishes_normally(run):
    cancel_flag(run)
    run.intents = ["stop"]

    assert await run.go() == {"status": "done", "downloaded": 2}
    assert run.steps()[-2:] == [("status", "done"), ("sub", "done", {"advance_success": True})]


async def test_redis_cancel_flag_with_stop_and_partial_result_keeps(run):
    cancel_flag(run)
    run.result = make_result("partial")
    run.intents = [None, "stop"]

    assert (await run.go())["outcome"] == "stopped"
    assert [s[0] for s in run.steps()][:6] == ["download", "cookies", "redis.delete", "intent", "intent", "claim"]


async def test_database_cancel_before_finalize_discards(run):
    run.db_cancelled = True

    assert await run.go() == {"status": "cancelled"}
    assert run.steps() == [
        *RAN, PID, ("progress", "Complete"), ("db_cancel",), ("intent",),
        ("cleanup",), ("status", "cancelled"), ("sub", "cancelled"),
    ]  # fmt: skip


async def test_database_cancel_with_stop_intent_keeps(run):
    run.db_cancelled = True
    run.intents = ["stop"]

    assert (await run.go())["outcome"] == "stopped"
    assert [s[0] for s in run.steps()][3:8] == ["progress", "db_cancel", "intent", "claim", "sub"]


# ── post-processing verdicts ────────────────────────────────────────────

VERDICTS = {
    "done": (
        {},
        {},
        "Complete",
        ("status", "done"),
        ("sub", "done", {"advance_success": True}),
        {"status": "done", "downloaded": 2},
    ),
    "failed_run_that_fetched": (
        {"status": "failed", "error": "wall"},
        {},
        "Complete",
        ("status", "partial", "wall"),
        ("sub", "partial", "wall"),
        {"status": "partial", "downloaded": 2, "failed_pages": [], "error": "wall"},
    ),
    "partial_without_error": (
        {"status": "partial"},
        {},
        "Complete",
        ("status", "partial", "Partial download"),
        ("sub", "partial", "Partial download"),
        {"status": "partial", "downloaded": 2, "failed_pages": [], "error": None},
    ),
    "failed_pages": (
        {"failed_pages": [3, 1]},
        {},
        "Partial — 2 pages failed",
        ("status", "partial", "Partial — 2 pages failed"),
        ("sub", "partial", "Partial — 2 pages failed"),
        {"status": "partial", "downloaded": 2, "failed_pages": [1, 3], "error": None},
    ),
    "failed_pages_with_error": (
        {"failed_pages": [1], "error": "x"},
        {},
        "Partial — 1 pages failed",
        ("status", "partial", "Partial — 1 pages failed; x"),
        ("sub", "partial", "Partial — 1 pages failed; x"),
        {"status": "partial", "downloaded": 2, "failed_pages": [1], "error": "x"},
    ),
    "import_failures": (
        {},
        {"import_failures": ({"filename": "a", "error_type": "E", "error": "m"},)},
        "Complete",
        ("status", "partial", "Partial — 1 file(s) failed to import (2 succeeded)"),
        ("sub", "partial", "Partial — 1 file(s) failed to import (2 succeeded)"),
        {"status": "partial", "downloaded": 2, "failed_pages": [], "error": None},
    ),
    "all_imports_failed": (
        {},
        {"download_status": "failed", "import_failures": ({"filename": "a", "error_type": "E", "error": "m"},)},
        "Complete",
        ("status", "failed", "All downloaded files failed to import: a (E: m)"),
        ("sub", "failed", "All downloaded files failed to import: a (E: m)"),
        {"status": "failed", "error": "All downloaded files failed to import: a (E: m)", "import_failures": 1},
    ),
    "all_imports_failed_without_details": (
        {},
        {"download_status": "failed"},
        "Complete",
        ("status", "failed", "All downloaded files failed to import"),
        ("sub", "failed", "All downloaded files failed to import"),
        {"status": "failed", "error": "All downloaded files failed to import", "import_failures": 0},
    ),
}


@pytest.mark.parametrize("case", VERDICTS)
async def test_post_processing_verdict(run, case):
    result_kwargs, importer_attrs, text, status, sub, returned = VERDICTS[case]
    run.result = make_result(**result_kwargs)
    for name, value in importer_attrs.items():
        setattr(run.importer, name, value)
    run.files = ["1.jpg"]
    partial = returned["status"] == "partial" and (
        run.result.status in ("failed", "partial") or bool(run.result.failed_pages)
    )

    assert await run.go() == returned

    expected = [("download",)]
    if run.result.status in ("done", "partial"):
        expected.append(("cookies", None, {}))
    expected.append(PID)
    if run.result.status != "done":
        expected.append(("intent",))
    expected += [("progress", text), ("db_cancel",), ("finalize", partial)]
    if importer_attrs.get("import_failures"):
        expected.append(("progress", text))
    assert run.steps() == [*expected, status, sub]


@pytest.mark.parametrize(
    ("skipped", "text", "advance", "extra"),
    [
        (0, "Complete", False, []),
        (4, "Up to date — 4 already saved", True, [("link_saved", "ehentai")]),
    ],
)
async def test_run_that_downloaded_nothing(run, skipped, text, advance, extra):
    run.result = make_result(downloaded=0)
    run.importer.gallery_id = None

    async def _download(**kwargs):
        kwargs["options"]["diagnostic_ctx"]["skipped"] = skipped
        return run.result

    run._download = _download

    assert await run.go() == {"status": "done", "downloaded": 0}
    steps = run.steps()
    if extra:
        assert steps[2][0] == "link_saved"
    assert [s for s in steps if s[0] == "progress"] == [("progress", text)]
    assert steps[-3:] == [("db_cancel",), ("status", "done"), ("sub", "done", {"advance_success": advance})]
    assert run.progress[-1].get("outcome") == ("already_saved" if skipped else None)


async def test_new_and_skipped_files_and_the_whole_final_progress(run):
    run.result = make_result(total=7)

    async def _download(**kwargs):
        ctx = kwargs["options"]["diagnostic_ctx"]
        ctx.update(skipped=5, source_summary={"a": 1})
        return run.result

    run._download = _download
    run.importer.skipped_duplicate_count = 1

    assert await run.go() == {"status": "done", "downloaded": 2}
    progress = dict(run.progress[-1])
    for key in ("started_at", "last_update_at", "speed"):
        assert key in progress
        del progress[key]
    assert progress == {
        "total": 7,
        "downloaded": 2,
        "skipped": 5,
        "status_text": "Complete — 2 new, 5 already saved",
        "gdl_state": "done",
        "source_summary": {"a": 1},
        "import_skipped": {"duplicate": 1, "excluded": 0, "invalid": 0},
        "title": "T",
        "gallery_id": 42,
    }


async def test_fallback_import_runs_before_the_job_is_done(run):
    run.importer.gallery_id = None
    run.files = ["1.jpg"]
    run.patches["worker.importer.import_job"] = run.rec("fallback", {"status": "done"})

    assert await run.go() == {"status": "done", "downloaded": 2}
    assert [s[0] for s in run.steps()][-4:] == ["db_cancel", "fallback", "status", "sub"]


@pytest.mark.parametrize(("fetched", "status"), [(2, "partial"), (0, "failed")])
async def test_post_processing_exception(run, fetched, status):
    run.result = make_result(fetched=fetched)
    run.files = ["1.jpg"]
    run.importer.finalize = AsyncMock(side_effect=OSError("nfs"))
    err = "Post-download error: nfs"

    assert await run.go() == {"status": status, "downloaded": 2, "error": "nfs"}
    assert run.steps()[-2:] == [("status", status, err), ("sub", status, err)]


async def test_failed_terminal_write_is_retried_by_the_post_processing_guard(run):
    calls = []

    async def _status(job_id, status, *args):
        calls.append((status, *args))
        if status == "done":
            raise RuntimeError("db")
        return True

    run.patches["worker.download._set_job_status"] = _status

    assert (await run.go())["status"] == "partial"
    assert calls == [("done",), ("partial", "Post-download error: db")]


# ── side work around the run ────────────────────────────────────────────


@pytest.mark.parametrize("status", ["failed", "done"])
async def test_persona_cooldown_is_marked_before_the_verdict(run, status):
    run.persona_id = 3
    identity = MagicMock(persona_id=3)
    identity.network_options.return_value = {"proxy": "p"}
    run.patches |= {
        "services.egress_persona.prepare_persona_run": AsyncMock(return_value=(identity, None, {})),
        "services.egress_persona.throttle_signal": MagicMock(return_value="429"),
        "services.egress_persona.mark_persona_cooldown": run.rec("cooldown"),
    }
    run.result = make_result(status, downloaded=0)

    await run.go()

    assert run.options["persona"] == {"proxy": "p"}
    steps = run.steps()
    if status == "failed":
        assert steps.index(("cooldown", 3, "ehentai", "429")) == steps.index(PID) + 1
    else:
        assert "cooldown" not in [s[0] for s in steps]


async def test_plugin_options_and_live_progress_snapshot(run):
    run.job.options = {"job_context": "subscription", "last_completed_at": "2026-01-02T03:04:05"}
    run.importer.existing_page_nums = {1}
    run.importer.skipped_invalid_count = 2

    async def _download(**kwargs):
        run.options = kwargs["options"]
        kwargs["options"]["diagnostic_ctx"].update(
            gdl_state="sleeping", gdl_state_seconds=12, current_file="f", current_file_page=3, recent_log=["l"]
        )
        await kwargs["on_progress"](1, 4)
        return make_result()

    run._download = _download

    await run.go()

    assert set(run.options) == {
        "job_context", "last_completed_at", "config_id", "sem_heartbeat", "inactivity_timeout",
        "timing_ctx", "diagnostic_ctx", "mode", "skip_pages",
    }  # fmt: skip
    assert run.options["last_completed_at"] == datetime(2026, 1, 2, 3, 4, 5)
    assert (run.options["job_context"], run.options["mode"], run.options["config_id"]) == (
        "subscription",
        "download",
        run.jid,
    )
    live = dict(run.progress[0])
    timing = live.pop("timing")
    for key in ("started_at", "last_update_at", "speed"):
        del live[key]
    assert live == {
        "total": 4,
        "downloaded": 1,
        "skipped": 0,
        "status_text": "Rate-limit cooldown: 12s",
        "gdl_state": "sleeping",
        "current_file": "f",
        "current_file_page": 3,
        "gdl_state_seconds": 12,
        "recent_log": ["l"],
        "import_skipped": {"duplicate": 0, "excluded": 0, "invalid": 2},
        "title": "T",
        "gallery_id": 42,
    }
    assert set(timing) == {
        "semaphore_wait_ms", "total_pause_ms", "avg_page_ms", "last_page_ms", "idle_ms",
        "idle_timeout_ms", "started_at", "elapsed_ms",
    }  # fmt: skip


async def test_admission_token_is_released_after_the_terminal_write(run):
    from worker.download import download_job

    admission = MagicMock()
    admission.return_value.release = run.rec("release", True)
    decision = SimpleNamespace(
        claim=SimpleNamespace(acquired=True, token="tok", persona_id=None), key="ehentai", persona_mode=False
    )
    plugin = SimpleNamespace(meta=SimpleNamespace(source_id="ehentai", semaphore_key=None))

    async def _body(*args, **kwargs):
        run.log.append(("run",))
        raise RuntimeError("cancelled worker")

    with (
        patch("plugins.registry.plugin_registry", MagicMock(get_handler=AsyncMock(return_value=plugin))),
        patch(
            "core.site_config.site_config_service.get_effective_download_params",
            AsyncMock(return_value=DownloadParams()),
        ),
        patch("services.egress_persona.claim_download_slot", AsyncMock(return_value=decision)),
        patch("core.database.AsyncSessionLocal", run.factory),
        patch("worker.download.DownloadAdmission", admission),
        patch("worker.download._set_job_status", run.rec("status", True)),
        patch("worker.download._run_download_job", _body),
        patch("worker.download._wake_next_admission", run.rec("wake")),
        pytest.raises(RuntimeError),
    ):
        await download_job({}, "u", db_job_id=run.jid)

    assert [s[0] for s in run.steps()] == ["status", "run", "release", "wake"]


# ── a cancel that lands after the last guard ────────────────────────────


@pytest.fixture
def real_status(run, db_session_factory):
    """Write the job status for real, with the cancel route winning the race during finalize."""
    from sqlalchemy import update

    from db.models import DownloadJob
    from worker.download import _is_job_cancelled_in_db
    from worker.helpers import _set_job_status

    async def cancel_then_finalize(target_dir, *, partial):
        async with db_session_factory() as session:
            await session.execute(update(DownloadJob).where(DownloadJob.id == run.job.id).values(status="cancelled"))
            await session.commit()
        run.log.append(("finalize", partial))
        return 42

    run.files = ["1.jpg"]
    run.importer.finalize = AsyncMock(side_effect=cancel_then_finalize)
    run.patches["worker.download._set_job_status"] = _set_job_status
    run.patches["worker.download._is_job_cancelled_in_db"] = _is_job_cancelled_in_db
    run.patches["worker.helpers.AsyncSessionLocal"] = db_session_factory
    run.patches["worker.helpers.publish_job_event"] = run.rec("job_event")

    async def stored() -> str:
        async with db_session_factory() as session:
            return (await session.get(DownloadJob, run.job.id)).status

    return stored


@pytest.mark.parametrize("extra", [{}, {"failed_pages": [2]}])
async def test_cancel_during_finalize_is_not_overwritten_by_the_verdict(run, real_status, extra):
    """The user was told "cancelled"; the finished ingest must not turn that into done or partial."""
    run.result = make_result(**extra)

    assert await run.go() == {"status": "cancelled"}
    assert await real_status() == "cancelled"
    assert run.steps()[-1] == ("sub", "cancelled")
    names = [entry[0] for entry in run.log]
    # The ingest is committed and its archive rows are linked: rolling it back
    # would leave pages that no later run downloads again.
    assert "cleanup" not in names
    assert "job_event" not in names


async def test_exception_after_a_cancel_does_not_turn_the_job_failed(run, real_status):
    finalize = run.importer.finalize.side_effect

    async def cancel_then_raise(target_dir, *, partial):
        await finalize(target_dir, partial=partial)
        raise RuntimeError("late")

    run.importer.finalize = AsyncMock(side_effect=cancel_then_raise)

    assert await run.go() == {"status": "cancelled"}
    assert await real_status() == "cancelled"
