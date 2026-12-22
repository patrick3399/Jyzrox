"""Correlation id carried through logs, SAQ jobs and activity rows (ADR 0031)."""

import uuid
from contextvars import ContextVar

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def current_request_id() -> str | None:
    return request_id_var.get()


async def bind_job_request_id(ctx: dict) -> None:
    """SAQ ``before_process`` hook: restore the enqueuing request's id for this job.

    Jobs enqueued outside a request (cron, startup recovery) get a job-scoped id so
    their own log lines still correlate.
    """
    job = ctx.get("job") if isinstance(ctx, dict) else None
    meta = getattr(job, "meta", None)
    rid = meta.get("request_id") if isinstance(meta, dict) else None
    request_id_var.set(rid if isinstance(rid, str) and rid else f"job-{new_request_id()}")
