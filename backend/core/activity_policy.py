"""Which HTTP requests and bus events become activity rows (ADR 0031).

Modelled on Kubernetes audit policy: writes are recorded, reads are not, and a
short exclusion list drops writes that are really reads or progress pings.
Event types are listed by value so this module does not import core.events
(core.events imports it lazily).
"""

import re

RECORDED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# (method, route template). The method matters: POST /api/history/ is a ping,
# DELETE /api/history/ clears the history and is recorded.
HTTP_EXCLUDED_ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (method, re.compile(pattern))
    for method, pattern in (
        # Sent automatically while reading or browsing.
        ("POST", r"^/api/history/?$"),
        ("POST", r"/progress$"),
        ("PUT", r"/progress$"),
        ("POST", r"^/api/library/read-events$"),
        ("POST", r"^/api/library/galleries/\{source\}/\{source_id\}/check-update$"),
        # POST used as a read: queries, previews, searches, connectivity checks.
        ("POST", r"^/api/explorer/(query|selections|merge/preview)$"),
        ("POST", r"^/api/explorer/physical/\{library_id\}/refresh-size$"),
        ("POST", r"^/api/datasets/\{dataset_id\}/filters/preview$"),
        ("POST", r"^/api/import/batch/scan$"),
        ("POST", r"^/api/saucenao/(search|batch)$"),
        ("POST", r"^/api/eh/image-search$"),
        ("POST", r"^/api/settings/credentials/ehentai/cookies-check$"),
        ("POST", r"^/api/novels/remote/(hostkeys|test)$"),
        ("POST", r"^/api/admin/sites/probe$"),
        # Written by log_audit with outcome detail.
        ("POST", r"^/api/auth/(login|logout|setup)$"),
    )
)

PERSISTED_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "download.enqueued",
        "download.completed",
        "download.failed",
        "download.cancelled",
        "download.paused",
        "gallery.deleted",
        "gallery.restored",
        "import.completed",
        "import.failed",
        "subscription.created",
        "subscription.deleted",
        "subscription.checked",
        "subscription.failing",
        "subscription_group.completed",
        "dedup.scan_completed",
        "dedup.pair_resolved",
        "trash.cleaned",
        "rescan.completed",
        "reconciliation.completed",
        "ehtag.sync_completed",
        "system.gdl_upgraded",
        "system.gdl_upgrade_failed",
        "system.worker_recovered",
        "system.alert",
        "system.disk_low",
        "system.memory_high",
        "system.oom_killed",
        "system.worker_unclean_exit",
        "system.log_level_changed",
        "adaptive.blocked",
    }
)

FAILED_EVENT_TYPES: frozenset[str] = frozenset(
    {"download.failed", "import.failed", "system.gdl_upgrade_failed", "subscription.failing"}
)


def should_record_http(method: str, route: str | None, user_id: int | None) -> bool:
    if method not in RECORDED_METHODS or user_id is None or route is None:
        return False
    return not any(method == m and p.search(route) for m, p in HTTP_EXCLUDED_ROUTES)


def should_persist_event(event_type_value: str) -> bool:
    return event_type_value in PERSISTED_EVENT_TYPES


def http_outcome(status: int) -> str:
    if status in (401, 403):
        return "denied"
    return "ok" if status < 400 else "failed"
