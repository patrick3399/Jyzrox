"""Redis caching helpers with named operations for each cache key pattern."""

import json
import logging
from typing import Any

from redis.exceptions import RedisError

from core.config import settings
from core.redis_client import get_redis
from services.redis_memory import image_cache_writes_admitted

logger = logging.getLogger(__name__)

# TTLs (seconds)
# EhViewer caches gallery detail in LruCache (no TTL, 25 entries) and
# pTokens persistently on disk.  We use generous Redis TTLs to match.
_TTL_GALLERY = 86400  # 24h — gallery metadata (rarely changes)
_TTL_IMAGELIST = 604800  # 7d  — image token list (pTokens are stable)
# Preview URLs on *.hath.network are signed and answer 404 once expired; the exact
# lifetime is not documented. Applies to every cache holding them, browser included.
TTL_PREVIEW_URLS = 3600  # 1h
_TTL_PROXY_IMAGE = 86400  # 24h — proxied image bytes
_TTL_CDN_THUMB = 86400  # 24h — EH CDN thumbnails
_TTL_SEARCH = 300  # 5m  — search results

MAX_IMAGE_CACHE_BYTES = 5 * 1024 * 1024  # Skip caching images > 5 MB


# ── Generic helpers ──────────────────────────────────────────────────


async def get_json(key: str) -> Any | None:
    raw = await get_redis().get(key)
    return json.loads(raw) if raw else None


async def set_json(key: str, value: Any, ttl: int) -> None:
    """Best-effort: a cache that cannot be written must not fail its caller."""
    try:
        await get_redis().setex(key, ttl, json.dumps(value, ensure_ascii=False))
    except RedisError as exc:
        logger.warning("Cache write skipped for %s: %s", key, exc)


async def get_bytes(key: str) -> bytes | None:
    return await get_redis().get(key)


async def set_bytes(key: str, value: bytes, ttl: int) -> None:
    """Cache image bytes, best-effort and only while Redis has room for them.

    Redis runs `noeviction` because it also holds sessions, locks and queue
    state (ADR 0006). Image bytes are the one cache large enough to fill it, so
    they stop being admitted before that state is squeezed (ADR 0018).
    """
    if len(value) > MAX_IMAGE_CACHE_BYTES:
        logger.debug("Skip cache %s: %d bytes exceeds limit", key, len(value))
        return
    redis = get_redis()
    if not await image_cache_writes_admitted(redis, settings.redis_image_cache_admit_max_pct):
        logger.debug("Skip cache %s: Redis is above the image-cache admission watermark", key)
        return
    try:
        await redis.setex(key, ttl, value)
    except RedisError as exc:
        logger.warning("Cache write skipped for %s: %s", key, exc)


# ── Named cache operations ───────────────────────────────────────────


async def get_gallery_cache(gid: int) -> dict | None:
    return await get_json(f"eh:gallery:{gid}")


async def set_gallery_cache(gid: int, data: dict) -> None:
    await set_json(f"eh:gallery:{gid}", data, _TTL_GALLERY)


async def get_imagelist_cache(gid: int) -> dict | None:
    """Returns {str(page_num): image_page_token} or None."""
    return await get_json(f"eh:imagelist:{gid}")


async def set_imagelist_cache(gid: int, data: dict) -> None:
    await set_json(f"eh:imagelist:{gid}", data, _TTL_IMAGELIST)


async def get_preview_cache(gid: int) -> dict | None:
    """Returns {str(page_num): preview_url_or_sprite_info} or None."""
    return await get_json(f"eh:previews:{gid}")


async def set_preview_cache(gid: int, data: dict) -> None:
    await set_json(f"eh:previews:{gid}", data, TTL_PREVIEW_URLS)


async def get_proxied_image(gid: int, page: int) -> bytes | None:
    return await get_bytes(f"thumb:proxied:{gid}:{page}")


async def set_proxied_image(gid: int, page: int, data: bytes) -> None:
    await set_bytes(f"thumb:proxied:{gid}:{page}", data, _TTL_PROXY_IMAGE)


async def get_cdn_thumb(url_hash: str) -> bytes | None:
    return await get_bytes(f"thumb:cdn:{url_hash}")


async def set_cdn_thumb(url_hash: str, data: bytes) -> None:
    await set_bytes(f"thumb:cdn:{url_hash}", data, _TTL_CDN_THUMB)


# ── Pixiv cache operations ───────────────────────────────────────────

_TTL_PIXIV_SEARCH = 300  # 5min
_TTL_PIXIV_ILLUST = 3600  # 1h
_TTL_PIXIV_USER = 1800  # 30min
_TTL_PIXIV_IMAGE = 86400  # 24h

_PIXIV_SEARCH_PREFIX = "pixiv:search:"


async def get_pixiv_search_cache(key: str) -> dict | None:
    return await get_json(f"{_PIXIV_SEARCH_PREFIX}{key}")


async def set_pixiv_search_cache(key: str, data: dict) -> None:
    await set_json(f"{_PIXIV_SEARCH_PREFIX}{key}", data, _TTL_PIXIV_SEARCH)


async def invalidate_pixiv_search_cache(*scopes: str) -> None:
    """Drop every cached page of the given lists, e.g. "my_bookmarks".

    A scope is the leading segment of the key handed to set_pixiv_search_cache.
    Best-effort: the pages expire on their own, so a failed purge must not fail
    the write that made them stale.
    """
    try:
        redis = get_redis()
        for scope in scopes:
            cursor = 0
            while True:
                cursor, keys = await redis.scan(cursor, match=f"{_PIXIV_SEARCH_PREFIX}{scope}:*", count=200)
                if keys:
                    await redis.delete(*keys)
                if cursor == 0:
                    break
    except RedisError as exc:
        logger.warning("Pixiv cache invalidation skipped for %s: %s", ", ".join(scopes), exc)


async def get_pixiv_illust_cache(illust_id: int) -> dict | None:
    return await get_json(f"pixiv:illust:{illust_id}")


async def set_pixiv_illust_cache(illust_id: int, data: dict) -> None:
    await set_json(f"pixiv:illust:{illust_id}", data, _TTL_PIXIV_ILLUST)


async def get_pixiv_user_cache(user_id: int) -> dict | None:
    return await get_json(f"pixiv:user:{user_id}")


async def set_pixiv_user_cache(user_id: int, data: dict) -> None:
    await set_json(f"pixiv:user:{user_id}", data, _TTL_PIXIV_USER)


async def get_pixiv_image_cache(url_hash: str) -> bytes | None:
    return await get_bytes(f"pixiv:img:{url_hash}")


async def set_pixiv_image_cache(url_hash: str, data: bytes) -> None:
    await set_bytes(f"pixiv:img:{url_hash}", data, _TTL_PIXIV_IMAGE)


# Every prefix written through set_bytes, with the TTL it is written with. The
# worker's trim ranks keys by age (TTL minus what remains), and only looks under
# these prefixes: a new image cache must be registered here or it is unbounded.
IMAGE_CACHE_TTLS: dict[str, int] = {
    "thumb:proxied:": _TTL_PROXY_IMAGE,
    "thumb:cdn:": _TTL_CDN_THUMB,
    "pixiv:img:": _TTL_PIXIV_IMAGE,
}


async def push_system_alert(message: str) -> None:
    """Best-effort: alerts are raised from error paths and must not mask them."""
    try:
        r = get_redis()
        raw = await r.lrange("system:alerts", 0, 49)
        existing = {v.decode() if isinstance(v, bytes) else v for v in raw}
        if message in existing:
            return
        await r.lpush("system:alerts", message)
        await r.ltrim("system:alerts", 0, 49)  # Keep last 50
    except RedisError as exc:
        logger.warning("System alert not stored (%s): %s", message, exc)


async def get_system_alerts() -> list[str]:
    r = get_redis()
    raw = await r.lrange("system:alerts", 0, 49)
    alerts: list[str] = []
    seen: set[str] = set()
    for value in raw:
        msg = value.decode() if isinstance(value, bytes) else value
        if msg in seen:
            continue
        seen.add(msg)
        alerts.append(msg)
    return alerts


async def dismiss_system_alert(message: str) -> int:
    r = get_redis()
    removed = await r.lrem("system:alerts", 0, message)
    return int(removed or 0)


async def clear_system_alerts() -> None:
    await get_redis().delete("system:alerts")


# ── Account-scoped browse caches ─────────────────────────────────────

# Cached browse responses that depend on which site account made the request.
_ACCOUNT_SCOPED_PATTERNS: dict[str, tuple[str, ...]] = {
    "ehentai": ("eh:favorites:*", "eh:search:*"),
    "pixiv": (
        "pixiv:search:my_bookmarks:*",
        "pixiv:search:my_following:*",
        "pixiv:search:following_feed:*",
    ),
}


async def purge_account_scoped_cache(source: str) -> int:
    """Drop cached responses tied to the previous active account of ``source``.

    Best-effort: if Redis is unavailable the stale entries simply live out their
    TTL (at most five minutes), so this must never fail the account switch.
    """
    patterns = _ACCOUNT_SCOPED_PATTERNS.get(source, ())
    removed = 0
    try:
        for pattern in patterns:
            async for key in get_redis().scan_iter(match=pattern, count=200):
                removed += int(await get_redis().unlink(key))
    except RedisError as exc:
        logger.warning("[cache] could not purge account-scoped cache for %s: %s", source, exc)
    return removed
