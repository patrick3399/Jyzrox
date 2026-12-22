"""Runtime log level (trace threshold) persisted in Redis."""

import json
import logging

LOG_LEVEL_KEYS: dict[str, str] = {
    "api": "log_level:api",
    "worker": "log_level:worker",
}

VALID_LEVELS: set[str] = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}

LOG_LEVEL_CHANNEL = "log_level:changed"


async def read_log_level(source: str) -> str:
    """Read the persisted log level for *source* from Redis.

    Returns the level string (e.g. 'DEBUG') or 'INFO' if not set / invalid.
    """
    try:
        from core.redis_client import get_redis

        r = get_redis()
        key = LOG_LEVEL_KEYS.get(source, f"log_level:{source}")
        raw = await r.get(key)
        if raw is not None:
            level = raw.decode() if isinstance(raw, bytes) else str(raw)
            level = level.upper()
            if level in VALID_LEVELS:
                return level
    except Exception:
        pass
    return "INFO"


async def apply_log_level_from_redis(source: str) -> str:
    """Read log level from Redis and apply it to the root logger."""
    level = await read_log_level(source)
    logging.getLogger().setLevel(level)
    return level


async def set_log_level(source: str, level: str) -> None:
    """Persist log level to Redis and publish a change notification."""
    from core.redis_client import get_redis

    r = get_redis()
    key = LOG_LEVEL_KEYS.get(source, f"log_level:{source}")
    await r.set(key, level)
    await r.publish(LOG_LEVEL_CHANNEL, json.dumps({"source": source, "level": level}))
