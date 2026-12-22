"""HTTP and job executions in the trace tier (ADR 0031)."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from core.request_context import bind_job_request_id
from core.request_middleware import HttpRecord
from core.trace_hooks import observe_http_trace, trace_job_finish, trace_job_start

_SHARE = "/api/gallery-management/shares/"


def _rec(path="/api/library/galleries", route="/api/library/galleries", status=200, duration=12.5):
    return HttpRecord("0123456789abcdef", "GET", path, route, status, duration, 1, "192.168.10.88")


def _traced(rec) -> dict | None:
    with patch("core.telemetry.sink.add") as add:
        observe_http_trace(rec)
    if not add.called:
        return None
    stream, entry = add.call_args.args
    assert stream == "tr:http"
    return entry


def test_http_trace_records_reads_with_timing():
    entry = _traced(_rec())
    assert (entry["method"], entry["route"], entry["status"], entry["dur_ms"], entry["user_id"], entry["rid"]) == (
        "GET",
        "/api/library/galleries",
        200,
        12.5,
        1,
        "0123456789abcdef",
    )
    assert (entry["path"], entry["ip"]) == ("/api/library/galleries", "192.168.10.88")


def test_http_trace_skips_health_probes():
    assert _traced(_rec("/api/health", "/api/health")) is None
    assert _traced(_rec("/api/ready", "/api/ready")) is None


@pytest.mark.parametrize(("status", "duration"), [(200, 3.0), (401, 3.0), (200, 499.9)])
def test_http_trace_skips_passing_media_auth_checks(status, duration):
    """nginx sends one per image; they would evict every useful row."""
    assert _traced(_rec("/api/auth/check", "/api/auth/check", status, duration)) is None


@pytest.mark.parametrize(("status", "duration"), [(403, 3.0), (429, 3.0), (500, 3.0), (200, 500.0), (401, 800.0)])
def test_http_trace_keeps_failing_or_slow_media_auth_checks(status, duration):
    entry = _traced(_rec("/api/auth/check", "/api/auth/check", status, duration))
    assert entry["status"] == status


@pytest.mark.parametrize(
    ("path", "route"),
    [
        (_SHARE + "s3cr3t-token", _SHARE + "{token}"),
        (_SHARE + "s3cr3t-token/images/4", _SHARE + "{token}/images/{image_id}"),
        # Rejected before routing (rate limit) or unmatched: there is no template.
        (_SHARE + "s3cr3t-token", None),
        (_SHARE + "s3cr3t-token/nope", None),
    ],
)
def test_http_trace_never_stores_a_share_token(path, route):
    entry = _traced(_rec(path, route, status=429 if route is None else 200))
    assert "s3cr3t" not in json.dumps(entry)


def test_http_trace_uses_the_route_template_for_share_urls():
    entry = _traced(_rec(_SHARE + "tok/images/4", _SHARE + "{token}/images/{image_id}"))
    assert entry["path"] == _SHARE + "{token}/images/{image_id}"


def test_http_trace_caps_the_path():
    entry = _traced(_rec("/api/" + "a" * 2000, None, status=404))
    assert len(entry["path"]) == 500


def _job(result=None, status="complete", error=None):
    return SimpleNamespace(
        function="download_job",
        queue=SimpleNamespace(name="interactive"),
        key="dispatch:a:b",
        status=status,
        attempts=1,
        result=result,
        error=error,
        meta={},
    )


async def _finish(job) -> dict | None:
    ctx = {"job": job}
    await trace_job_start(ctx)
    with patch("core.telemetry.sink.add") as add:
        await trace_job_finish(ctx)
    if not add.called:
        return None
    stream, entry = add.call_args.args
    assert stream == "tr:job"
    return entry


async def test_job_trace_records_real_executions_with_duration():
    entry = await _finish(_job({"status": "done"}))
    assert (entry["fn"], entry["queue"], entry["status"]) == ("download_job", "interactive", "complete")
    assert entry["dur_ms"] >= 0 and entry["err"] is None


@pytest.mark.parametrize("result", [{"status": "queued", "queue_position": 3}, {"status": "ignored"}])
async def test_job_trace_skips_admission_redeliveries(result):
    assert await _finish(_job(result)) is None


async def test_job_trace_error_is_redacted_capped_and_keeps_the_raising_end():
    error = "Traceback\n" + "frame\n" * 300 + "ConnectionError: redis://:hunter2@redis:6379 refused"
    entry = await _finish(_job(status="failed", error=error))
    assert len(entry["err"]) == 500
    assert entry["err"].endswith("redis://:***@redis:6379 refused")


async def test_job_trace_hook_failure_does_not_reach_the_worker():
    with patch("core.telemetry.sink.add", side_effect=RuntimeError("boom")):
        await trace_job_finish({"job": _job()})


def test_every_saq_worker_traces_job_executions(monkeypatch):
    from worker import build_workers
    from worker.memory import after_process_hook

    for worker in build_workers():
        before, after = list(worker.before_process), list(worker.after_process)
        assert before.index(bind_job_request_id) < before.index(trace_job_start)
        assert trace_job_finish in after and after_process_hook in after
