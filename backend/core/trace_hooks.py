"""HTTP requests and SAQ job executions into the trace tier (ADR 0031)."""

import time

from core.log_redaction import mask_path_secrets, redact_secrets
from core.request_context import current_request_id
from core.request_middleware import HttpRecord

_UNTRACED_PATHS = frozenset({"/api/health", "/api/ready"})
# nginx calls this once per media file, which would evict every other row.
_MEDIA_AUTH_PATH = "/api/auth/check"
_SLOW_MS = 500
# download_job returns these while waiting for an admission slot; at ~630 waiting
# jobs x every 5 s they would evict every real execution from tr:job.
_UNTRACED_RESULT_STATUSES = frozenset({"queued", "ignored"})
_TEXT_MAX = 500


def _stored_path(rec: HttpRecord) -> str:
    # Share URLs are capabilities (BR-006): the token must not be kept. The mask
    # also covers requests rejected before routing, which have no template.
    if rec.route and "{token}" in rec.route:
        return rec.route[:_TEXT_MAX]
    return mask_path_secrets(rec.path)[:_TEXT_MAX]


def observe_http_trace(rec: HttpRecord) -> None:
    from core.telemetry import sink

    if rec.path in _UNTRACED_PATHS:
        return
    if rec.path == _MEDIA_AUTH_PATH and rec.duration_ms < _SLOW_MS and (rec.status < 400 or rec.status == 401):
        return
    sink.add(
        "tr:http",
        {
            "ts": time.time(),
            "method": rec.method,
            "path": _stored_path(rec),
            "route": rec.route,
            "status": rec.status,
            "dur_ms": rec.duration_ms,
            "user_id": rec.user_id,
            "ip": rec.client_ip,
            "rid": rec.request_id,
        },
    )


async def trace_job_start(ctx: dict) -> None:
    ctx["_trace_started"] = time.monotonic()


async def trace_job_finish(ctx: dict) -> None:
    """SAQ ``after_process`` hook; SAQ has set status, result and error on the job by now."""
    try:
        from core.telemetry import sink

        job = ctx.get("job")
        if job is None:
            return
        result = getattr(job, "result", None)
        if isinstance(result, dict) and result.get("status") in _UNTRACED_RESULT_STATUSES:
            return
        started = ctx.get("_trace_started")
        status = getattr(job, "status", None)
        error = getattr(job, "error", None)
        sink.add(
            "tr:job",
            {
                "ts": time.time(),
                "fn": job.function,
                "queue": getattr(getattr(job, "queue", None), "name", None),
                "key": job.key,
                "status": getattr(status, "value", status),
                "attempts": getattr(job, "attempts", None),
                "dur_ms": None if started is None else round((time.monotonic() - started) * 1000, 1),
                "rid": current_request_id(),
                # Redact before cutting, and keep the end of the traceback.
                "err": mask_path_secrets(redact_secrets(str(error)))[-_TEXT_MAX:] if error else None,
            },
        )
    except Exception:
        pass  # tracing must not turn a finished job into a hook error
