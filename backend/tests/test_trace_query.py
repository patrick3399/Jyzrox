"""Trace filtering and issue grouping (ADR 0031)."""

from unittest.mock import AsyncMock, patch

from services.trace_query import TraceFilters, group_issues, matches, scan_trace


def test_http_filters_method_route_status_and_min_duration():
    e = {
        "method": "GET",
        "route": "/api/library/galleries",
        "path": "/api/library/galleries",
        "status": 200,
        "dur_ms": 850.0,
        "user_id": 1,
        "rid": "r",
    }
    assert matches("tr:http", e, TraceFilters(method="GET", route="/api/library", min_ms=500))
    assert not matches("tr:http", e, TraceFilters(status_min=400))
    assert not matches("tr:http", e, TraceFilters(min_ms=1000))
    assert not matches("tr:http", e, TraceFilters(method="POST"))
    assert not matches("tr:http", e, TraceFilters(user_id=2))
    assert not matches("tr:http", e, TraceFilters(rid="other"))


def test_log_filters_level_floor_logger_prefix_and_search():
    e = {"level": "WARNING", "logger": "worker.download", "msg": "Fanbox throttled", "rid": "r"}
    assert matches("tr:log", e, TraceFilters(level="WARNING", logger="worker", search="throttle"))
    assert not matches("tr:log", e, TraceFilters(level="ERROR"))


def test_job_filters_function_and_min_duration():
    e = {"fn": "download_job", "dur_ms": 20.0, "rid": "r"}
    assert matches("tr:job", e, TraceFilters(fn="download_job", search="down"))
    assert not matches("tr:job", e, TraceFilters(fn="import_job"))
    assert not matches("tr:job", e, TraceFilters(min_ms=100))


def test_group_issues_counts_by_logger_and_template_newest_first():
    entries = [
        {"ts": 3, "level": "ERROR", "logger": "saq", "tpl": "Upkeep failed %s", "msg": "Upkeep failed b"},
        {"ts": 2, "level": "WARNING", "logger": "core.auth", "tpl": "Session IP changed", "msg": "Session IP changed"},
        {
            "ts": 1,
            "level": "ERROR",
            "logger": "saq",
            "tpl": "Upkeep failed %s",
            "msg": "Upkeep failed a",
            "exc": "Traceback",
        },
        {"ts": 0, "level": "INFO", "logger": "worker", "tpl": "ok", "msg": "ok"},
    ]
    groups = group_issues(entries)
    assert [(g["logger"], g["count"], g["first_ts"], g["last_ts"]) for g in groups] == [
        ("saq", 2, 1, 3),
        ("core.auth", 1, 2, 2),
    ]
    assert groups[0]["sample"] == "Upkeep failed b" and groups[0]["exc"] == "Traceback"


def test_group_issues_counts_a_repeat_summary_as_its_repeats():
    """Newest first, so the summary is met before the record it summarises."""
    base = {"level": "ERROR", "logger": "saq", "tpl": "boom"}
    groups = group_issues(
        [{**base, "ts": 5, "msg": "↑ repeated 40 times", "repeats": 40}, {**base, "ts": 1, "msg": "boom"}]
    )
    assert (groups[0]["count"], groups[0]["sample"], groups[0]["first_ts"], groups[0]["last_ts"]) == (41, "boom", 1, 5)


async def test_scan_trace_pages_until_limit_and_returns_cursor():
    pages = [
        [("5-0", {"status": 500}), ("4-0", {"status": 200})],
        [("3-0", {"status": 502}), ("2-0", {"status": 200})],
        [],
    ]
    with patch("core.telemetry.sink.read", AsyncMock(side_effect=pages)) as read:
        out = await scan_trace("tr:http", TraceFilters(status_min=500), before=None, limit=2, chunk=2)
    assert [i["id"] for i in out["items"]] == ["5-0", "3-0"]
    assert out["next_before"] == "3-0" and out["scanned"] == 3
    assert read.await_args_list[1].kwargs["before"] == "4-0"


async def test_scan_trace_returns_a_cursor_at_the_scan_cap_and_none_at_the_end():
    rows = [("2-0", {"status": 200}), ("1-0", {"status": 200})]
    with patch("core.telemetry.sink.read", AsyncMock(side_effect=[rows])):
        capped = await scan_trace("tr:http", TraceFilters(status_min=500), None, limit=5, scan_cap=2, chunk=2)
    with patch("core.telemetry.sink.read", AsyncMock(side_effect=[rows, []])):
        ended = await scan_trace("tr:http", TraceFilters(status_min=500), None, limit=5, chunk=2)
    assert (capped["next_before"], ended["next_before"]) == ("1-0", None)
