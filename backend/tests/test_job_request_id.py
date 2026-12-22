"""Request ids ride SAQ job.meta from the api into the worker (ADR 0031)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.request_context import bind_job_request_id, current_request_id, request_id_var


async def test_enqueue_carries_current_request_id_in_job_meta():
    from core import queue as cq

    fake_queue = MagicMock()
    fake_queue.enqueue = AsyncMock(return_value="job")
    token = request_id_var.set("0123456789abcdef")
    try:
        with patch.object(cq, "get_queue", return_value=fake_queue):
            await cq._enqueue_routed("thumbnail_job", gallery_id=1)
    finally:
        request_id_var.reset(token)

    assert fake_queue.enqueue.await_args.kwargs["meta"] == {"request_id": "0123456789abcdef"}


async def test_enqueue_outside_any_request_sends_no_meta():
    from core import queue as cq

    fake_queue = MagicMock()
    fake_queue.enqueue = AsyncMock(return_value="job")
    with patch.object(cq, "get_queue", return_value=fake_queue):
        await cq._enqueue_routed("thumbnail_job", gallery_id=1)

    assert "meta" not in fake_queue.enqueue.await_args.kwargs


async def test_bind_job_request_id_restores_the_enqueuing_request_id():
    await bind_job_request_id({"job": SimpleNamespace(meta={"request_id": "0123456789abcdef"})})
    assert current_request_id() == "0123456789abcdef"


async def test_bind_job_request_id_mints_a_job_scoped_id_for_cron_jobs():
    await bind_job_request_id({"job": SimpleNamespace(meta={})})
    rid = current_request_id()
    assert rid is not None and rid.startswith("job-") and len(rid) == 20


def test_every_saq_worker_binds_the_request_id_before_processing(monkeypatch):
    import core.queue as core_queue
    from worker import build_workers

    monkeypatch.setattr(core_queue, "_queues", dict(core_queue._queues))  # same as tests/test_worker_queues.py
    for worker in build_workers():
        assert bind_job_request_id in list(worker.before_process or []), worker.queue.name
