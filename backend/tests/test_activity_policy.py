"""What becomes an activity row (ADR 0031)."""

import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Request
from fastapi.routing import iter_route_contexts

from core.activity import observe_http
from core.activity_policy import (
    FAILED_EVENT_TYPES,
    HTTP_EXCLUDED_ROUTES,
    PERSISTED_EVENT_TYPES,
    RECORDED_METHODS,
    http_outcome,
    should_persist_event,
    should_record_http,
)
from core.events import EventType
from core.request_middleware import HttpRecord


def _real_write_routes() -> set[tuple[str, str]]:
    import main

    return {
        (method, context.path)
        for context in iter_route_contexts(main.app.routes)
        for method in (getattr(context, "methods", None) or ())
        if method in RECORDED_METHODS
    }


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_http_policy_records_authenticated_writes(method):
    assert should_record_http(method, "/api/library/galleries/{gallery_id}", 1)


def test_http_policy_skips_reads_and_anonymous_requests():
    assert not should_record_http("GET", "/api/library/galleries", 1)
    assert not should_record_http("DELETE", "/api/library/galleries/{gallery_id}", None)
    assert not should_record_http("POST", None, 1)


@pytest.mark.parametrize(
    ("method", "route"),
    [
        ("POST", "/api/history/"),
        ("POST", "/api/library/galleries/{source}/{source_id}/progress"),
        ("PUT", "/api/novels/progress"),
        ("POST", "/api/explorer/query"),
        ("POST", "/api/auth/login"),
        ("POST", "/api/auth/logout"),
        ("POST", "/api/library/read-events"),
    ],
)
def test_http_policy_skips_progress_pings_read_posts_and_audited_auth(method, route):
    assert not should_record_http(method, route, 1)


@pytest.mark.parametrize("route", ["/api/history/", "/api/history/{entry_id}"])
def test_http_policy_records_history_deletion_although_the_ping_is_excluded(route):
    assert should_record_http("DELETE", route, 1)


def test_every_http_exclusion_matches_a_route_of_the_running_app():
    """A renamed route would silently start flooding the log (or stop being excluded)."""
    routes = _real_write_routes()
    for method, pattern in HTTP_EXCLUDED_ROUTES:
        assert any(m == method and pattern.search(path) for m, path in routes), (method, pattern.pattern)


def test_excluded_routes_of_the_running_app_are_exactly_the_reviewed_list():
    excluded = {(m, p) for m, p in _real_write_routes() if not should_record_http(m, p, 1)}
    assert excluded == {
        ("POST", "/api/auth/login"),
        ("POST", "/api/auth/logout"),
        ("POST", "/api/auth/setup"),
        ("POST", "/api/history/"),
        ("POST", "/api/library/galleries/{source}/{source_id}/progress"),
        ("PUT", "/api/novels/progress"),
        ("POST", "/api/library/read-events"),
        ("POST", "/api/library/galleries/{source}/{source_id}/check-update"),
        ("POST", "/api/explorer/query"),
        ("POST", "/api/explorer/selections"),
        ("POST", "/api/explorer/merge/preview"),
        ("POST", "/api/explorer/physical/{library_id}/refresh-size"),
        ("POST", "/api/datasets/{dataset_id}/filters/preview"),
        ("POST", "/api/import/batch/scan"),
        ("POST", "/api/saucenao/search"),
        ("POST", "/api/saucenao/batch"),
        ("POST", "/api/eh/image-search"),
        ("POST", "/api/settings/credentials/ehentai/cookies-check"),
        ("POST", "/api/novels/remote/hostkeys"),
        ("POST", "/api/novels/remote/test"),
        ("POST", "/api/admin/sites/probe"),
    }


def test_every_secret_looking_path_parameter_of_the_running_app_is_masked():
    params = {name for _, path in _real_write_routes() for name in re.findall(r"{(\w*(?:token|secret|key)\w*)", path)}
    # token_id is a row id; job_key is a SAQ job key. Neither grants anything.
    assert params == {"token", "token_prefix", "token_id", "job_key"}


def _record(method, route, path, **kwargs):
    return HttpRecord(
        request_id="0123456789abcdef",
        method=method,
        path=path,
        route=route,
        status=200,
        duration_ms=1.0,
        user_id=1,
        client_ip="10.0.0.1",
        **kwargs,
    )


@pytest.mark.parametrize(
    ("route", "path", "stored"),
    [
        # A client may send the whole session token where the 8-char prefix is expected.
        ("/api/auth/sessions/{token_prefix}", "/api/auth/sessions/" + "a" * 64, "/api/auth/sessions/aaaaaaaa"),
        ("/api/eh/favorites/{gid}/{token}", "/api/eh/favorites/123/0a1b2c3d4e", "/api/eh/favorites/123/***"),
        ("/api/settings/tokens/{token_id}", "/api/settings/tokens/5", "/api/settings/tokens/5"),
    ],
)
def test_observe_http_never_stores_a_secret_path_segment(route, path, stored):
    with patch("core.activity.record") as rec:
        observe_http(_record("DELETE", route, path))

    entry = rec.call_args.args[0]
    assert entry.details["path"] == stored
    assert entry.resource_id == route


def test_http_outcome_classifies_status_codes():
    assert [http_outcome(s) for s in (200, 204, 302, 401, 403, 404, 500)] == [
        "ok",
        "ok",
        "ok",
        "denied",
        "denied",
        "failed",
        "failed",
    ]


def test_every_policy_event_type_is_a_real_event_type():
    values = {e.value for e in EventType}
    assert values >= PERSISTED_EVENT_TYPES
    assert FAILED_EVENT_TYPES <= PERSISTED_EVENT_TYPES


def test_progress_and_semaphore_events_are_not_persisted():
    assert not should_persist_event(EventType.DOWNLOAD_PROGRESS.value)
    assert not should_persist_event(EventType.SEMAPHORE_CHANGED.value)


def _redis():
    redis = MagicMock()
    pipe = MagicMock()
    pipe.execute = AsyncMock(return_value=[])
    redis.pipeline = MagicMock(return_value=pipe)
    return redis, pipe


async def test_emit_persists_gallery_delete_with_actor_and_request_id():
    from core.events import emit
    from core.request_context import request_id_var

    redis, _ = _redis()
    token = request_id_var.set("0123456789abcdef")
    try:
        with patch("core.redis_client.get_redis", return_value=redis), patch("core.activity.record") as rec:
            await emit(EventType.GALLERY_DELETED, actor_user_id=3, resource_type="gallery", resource_id=9)
    finally:
        request_id_var.reset(token)

    entry = rec.call_args.args[0]
    assert (entry.action, entry.kind, entry.user_id, entry.actor_kind) == ("gallery.deleted", "event", 3, "user")
    assert (entry.resource_type, entry.resource_id, entry.request_id, entry.outcome) == (
        "gallery",
        "9",
        "0123456789abcdef",
        "ok",
    )


async def test_emit_persists_system_events_even_when_redis_is_down():
    from core.events import emit

    with (
        patch("core.redis_client.get_redis", side_effect=RuntimeError("redis down")),
        patch("core.activity.record") as rec,
    ):
        await emit(EventType.DOWNLOAD_FAILED, resource_type="download_job", resource_id="j1", error="boom")

    entry = rec.call_args.args[0]
    assert (entry.actor_kind, entry.outcome, entry.details) == ("system", "failed", {"error": "boom"})


async def test_job_progress_write_does_not_persist_a_download_event():
    """A download waiting for a slot rewrites its progress every 5 s while still `queued`."""
    from core.redis_client import publish_job_event

    redis, pipe = _redis()
    with patch("core.redis_client.get_redis", return_value=redis), patch("core.activity.record") as rec:
        await publish_job_event({"type": "job_update", "job_id": "j1", "status": "queued", "progress_only": True})

    rec.assert_not_called()
    assert [c.args[0] for c in pipe.publish.call_args_list] == ["events:download.enqueued", "events:all"]


async def test_job_status_transition_persists_a_download_event():
    from core.redis_client import publish_job_event

    redis, _ = _redis()
    with patch("core.redis_client.get_redis", return_value=redis), patch("core.activity.record") as rec:
        await publish_job_event({"type": "job_update", "job_id": "j1", "status": "done", "user_id": 2})

    assert rec.call_args.args[0].action == "download.completed"


async def test_set_job_progress_marks_its_event_as_progress_only():
    from worker.helpers import _set_job_progress

    job = MagicMock(status="queued", user_id=1)
    session = AsyncMock()
    session.get = AsyncMock(return_value=job)
    session.__aenter__.return_value = session
    with (
        patch("worker.helpers.AsyncSessionLocal", return_value=session),
        patch("worker.helpers.publish_job_event", new_callable=AsyncMock) as publish,
    ):
        await _set_job_progress("00000000-0000-0000-0000-000000000001", {"queue_position": 3})

    assert publish.await_args.args[0]["progress_only"] is True


async def test_real_app_write_is_recorded_as_http_activity(client):
    """Integration: the registered observer sees route template + user through the real middleware stack."""
    import main
    from core.auth import require_auth

    async def _auth(request: Request) -> dict:
        request.state.auth_user_id = 1
        return {"user_id": 1, "role": "admin"}

    main.app.dependency_overrides[require_auth] = _auth  # the client fixture clears overrides on exit
    with patch("core.activity.record") as rec:
        resp = await client.patch("/api/logs/levels", json={"source": "worker", "level": "INFO"})
    assert resp.status_code == 200
    http_rows = [c.args[0] for c in rec.call_args_list if c.args[0].kind == "http"]
    assert [(e.action, e.resource_id, e.user_id, e.outcome) for e in http_rows] == [
        ("http.patch", "/api/logs/levels", 1, "ok"),
    ]


async def test_log_audit_stores_the_request_id(db_session, db_session_factory):
    from sqlalchemy import text

    from core.audit import log_audit
    from core.request_context import request_id_var

    token = request_id_var.set("0123456789abcdef")
    try:
        with patch("core.audit.async_session", db_session_factory):
            await log_audit(1, "password_changed")
    finally:
        request_id_var.reset(token)

    row = (await db_session.execute(text("SELECT action, request_id, kind FROM audit_logs"))).one()
    assert tuple(row) == ("password_changed", "0123456789abcdef", "event")


@pytest.mark.parametrize(
    ("action", "outcome"),
    [
        ("login_failed", "failed"),
        ("password_change_failed", "failed"),
        ("login_success", "ok"),
        ("password_changed", "ok"),
        ("gallery.merge", "ok"),
    ],
)
async def test_log_audit_row_carries_an_outcome(db_session, db_session_factory, action, outcome):
    """Without it a failed login has no badge and is missing from the failures filter."""
    from sqlalchemy import text

    from core.audit import log_audit

    with patch("core.audit.async_session", db_session_factory):
        await log_audit(None, action)

    assert (await db_session.execute(text("SELECT outcome FROM audit_logs"))).scalar_one() == outcome


async def _set_status_and_record(current: str, new: str):
    from worker.helpers import _set_job_status

    job = MagicMock(status=current, user_id=1, progress=None)
    session = AsyncMock()
    session.get = AsyncMock(return_value=job)
    session.__aenter__.return_value = session
    redis, pipe = _redis()
    with (
        patch("worker.helpers.AsyncSessionLocal", return_value=session),
        patch("core.redis_client.get_redis", return_value=redis),
        patch("core.activity.record") as rec,
    ):
        assert await _set_job_status("00000000-0000-0000-0000-000000000001", new)
    return rec, pipe


async def test_worker_confirming_an_already_cancelled_job_adds_no_second_activity_row():
    """The cancel route wrote the row; the worker only repeats the status when it notices."""
    rec, pipe = await _set_status_and_record("cancelled", "cancelled")

    rec.assert_not_called()
    assert "events:download.cancelled" in [c.args[0] for c in pipe.publish.call_args_list]


async def test_worker_initiated_cancel_is_still_recorded():
    """A Pixiv sync cancels itself when its gallery is in the trash; no route recorded that."""
    rec, _ = await _set_status_and_record("running", "cancelled")

    assert rec.call_args.args[0].action == "download.cancelled"
