"""Tests for the application log viewer endpoints."""

from unittest.mock import AsyncMock, patch

import pytest

# ── Log Levels ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_log_levels_defaults(client, mock_redis):
    """GET /api/logs/levels returns INFO for both when no Redis keys set."""
    mock_redis.get = AsyncMock(return_value=None)
    resp = await client.get("/api/logs/levels")
    assert resp.status_code == 200
    data = resp.json()
    assert data["levels"]["api"] == "INFO"
    assert data["levels"]["worker"] == "INFO"


@pytest.mark.asyncio
async def test_get_log_levels_from_redis(client, mock_redis):
    """GET /api/logs/levels reads stored levels from Redis."""

    async def fake_get(key):
        if key == "log_level:api":
            return b"DEBUG"
        if key == "log_level:worker":
            return b"ERROR"
        return None

    mock_redis.get = AsyncMock(side_effect=fake_get)
    resp = await client.get("/api/logs/levels")
    assert resp.status_code == 200
    data = resp.json()
    assert data["levels"]["api"] == "DEBUG"
    assert data["levels"]["worker"] == "ERROR"


@pytest.mark.asyncio
async def test_set_log_level_api(client, mock_redis):
    """PATCH /api/logs/levels stores level in Redis and returns updated."""
    mock_redis.set = AsyncMock(return_value=True)
    mock_redis.publish = AsyncMock(return_value=1)
    resp = await client.patch("/api/logs/levels", json={"source": "api", "level": "DEBUG"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "api"
    assert data["level"] == "DEBUG"


@pytest.mark.asyncio
async def test_set_log_level_publishes_change(client, mock_redis):
    """PATCH /api/logs/levels publishes to log_level:changed channel."""
    mock_redis.set = AsyncMock(return_value=True)
    mock_redis.publish = AsyncMock(return_value=1)
    await client.patch("/api/logs/levels", json={"source": "worker", "level": "WARNING"})
    # Check that publish was called with the right channel
    publish_calls = [c for c in mock_redis.publish.call_args_list if "log_level:changed" in str(c)]
    assert len(publish_calls) >= 1


@pytest.mark.asyncio
async def test_set_log_level_invalid_returns_422(client, mock_redis):
    """Invalid level or source is rejected with 422."""
    resp = await client.patch("/api/logs/levels", json={"source": "api", "level": "INVALID"})
    assert resp.status_code == 422
    resp2 = await client.patch("/api/logs/levels", json={"source": "nginx", "level": "INFO"})
    assert resp2.status_code == 422


# ── Trace tier ──────────────────────────────────────────────────────


@pytest.fixture
def telemetry_sink():
    with patch("routers.logs.sink") as sink:
        sink.enabled = True
        sink.read = AsyncMock(return_value=[])
        sink.info = AsyncMock(return_value={"used_memory": 1, "streams": {}, "dropped": 0})
        sink.clear = AsyncMock(return_value=3)
        yield sink


@pytest.mark.asyncio
async def test_trace_endpoint_passes_filters_to_scan(client, telemetry_sink):
    out = {"items": [{"id": "1-0", "status": 500}], "next_before": None, "scanned": 1}
    with patch("routers.logs.scan_trace", AsyncMock(return_value=out)) as scan:
        resp = await client.get(
            "/api/logs/trace?stream=http&method=GET&status_min=500&min_ms=100&logger=saq&before=5-0&limit=10"
        )
    assert resp.status_code == 200 and resp.json() == out
    stream, filters, before, limit = scan.await_args.args
    assert (stream, before, limit) == ("tr:http", "5-0", 10)
    assert (filters.method, filters.status_min, filters.min_ms, filters.logger) == ("GET", 500, 100, "saq")


@pytest.mark.asyncio
async def test_trace_endpoint_rejects_a_malformed_cursor(client, telemetry_sink):
    assert (await client.get("/api/logs/trace?before=abc")).status_code == 422


@pytest.mark.asyncio
async def test_issues_endpoint_pages_the_log_stream_and_groups_warnings(client, telemetry_sink):
    rows = [("2-0", {"ts": 2, "level": "ERROR", "logger": "saq", "tpl": "boom", "msg": "boom"})]
    telemetry_sink.read = AsyncMock(side_effect=[rows, []])
    body = (await client.get("/api/logs/issues")).json()
    assert body["scanned"] == 1
    assert [(g["logger"], g["count"]) for g in body["issues"]] == [("saq", 1)]
    assert telemetry_sink.read.await_args_list[1].kwargs["before"] == "2-0"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"), [("get", "/api/logs/trace"), ("get", "/api/logs/issues"), ("delete", "/api/logs/")]
)
async def test_trace_endpoints_report_disabled_telemetry(client, telemetry_sink, method, path):
    telemetry_sink.enabled = False
    resp = await getattr(client, method)(path)
    assert (resp.status_code, resp.json()["detail"]) == (503, "telemetry_disabled")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"), [("get", "/api/logs/trace"), ("get", "/api/logs/issues"), ("delete", "/api/logs/")]
)
async def test_trace_endpoints_report_unreachable_telemetry_as_503(client, telemetry_sink, method, path):
    from redis.exceptions import ConnectionError as RedisConnectionError

    error = RedisConnectionError("Error -2 connecting to telemetry:6379")
    telemetry_sink.read = AsyncMock(side_effect=error)
    telemetry_sink.clear = AsyncMock(side_effect=error)
    with patch("core.telemetry.sink.read", AsyncMock(side_effect=error)):
        resp = await getattr(client, method)(path)
    assert (resp.status_code, resp.json()["detail"]) == (503, "telemetry_unavailable")


@pytest.mark.asyncio
async def test_telemetry_status_disabled_enabled_and_unreachable(client, telemetry_sink):
    assert (await client.get("/api/logs/telemetry")).json() == {
        "enabled": True,
        "used_memory": 1,
        "streams": {},
        "dropped": 0,
    }
    telemetry_sink.info = AsyncMock(side_effect=TimeoutError())
    assert (await client.get("/api/logs/telemetry")).json() == {"enabled": True, "error": "TimeoutError"}
    telemetry_sink.enabled = False
    assert (await client.get("/api/logs/telemetry")).json() == {"enabled": False}


@pytest.mark.asyncio
async def test_clear_logs_deletes_trace_streams(client, telemetry_sink):
    resp = await client.delete("/api/logs/")
    assert resp.json() == {"status": "ok", "deleted": 3}


@pytest.mark.asyncio
async def test_retired_log_list_and_retention_endpoints_are_gone(client):
    assert (await client.get("/api/logs/")).status_code == 405
    assert (await client.get("/api/logs/retention")).status_code == 404


@pytest.mark.asyncio
async def test_logs_requires_admin(make_client):
    """Non-admin users get 403."""
    async with make_client(user_id=2, role="member") as ac:
        for path in ("/api/logs/levels", "/api/logs/trace", "/api/logs/issues", "/api/logs/telemetry"):
            assert (await ac.get(path)).status_code == 403, path
