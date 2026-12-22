"""The memory monitor cron: worker cgroup memory, Redis memory and open files."""

import logging

from services.memory_diag import read_container_oom_kills
from worker.liveness import record_memory_sample

logger = logging.getLogger("worker")


async def _check_oom_kills(ctx: dict) -> int | None:
    """Alert on any rise in the cgroup's cumulative ``oom_kill`` count.

    Returns the current count. The baseline lives in ``ctx`` on purpose: the
    counter and the worker process share a lifetime, because the restart that
    resets the cgroup is the same restart that clears ``ctx``. Persisting the
    baseline would make a fresh run compare against a dead cgroup's total.
    """
    oom_kills = read_container_oom_kills()
    if oom_kills is None:
        return None

    seen = ctx.get("_oom_kill_seen")
    ctx["_oom_kill_seen"] = oom_kills
    if seen is None or oom_kills <= seen:
        return oom_kills

    from core.events import EventType, emit_safe

    killed = oom_kills - seen
    await emit_safe(
        EventType.SYSTEM_OOM_KILLED,
        resource_type="worker",
        killed=killed,
        total=oom_kills,
    )
    logger.error(
        "[memory_monitor] OOM KILL: %d process(es) killed under the container limit since the last tick "
        "(cgroup total %d). The worker survived, so a job died silently — check for stalled work.",
        killed,
        oom_kills,
    )
    return oom_kills


_REDIS_ALERT_MESSAGES = {
    "high": "Redis memory is still high after trimming the image cache",
    "unbounded": "Redis has no maxmemory limit",
    "unsafe_policy": "Redis eviction policy is not noeviction",
}


async def _trim_image_cache_if_needed(redis, sample):
    """Trim the oldest image-cache keys once Redis crosses the high watermark.

    Returns the sample the alert should be judged on: a fresh one after a trim,
    otherwise the one passed in. Never raises; a monitor must not fail its cron.
    """
    from core.config import settings

    if sample is None:
        return sample
    limit_bytes = int(sample["limit_bytes"])
    used_bytes = int(sample["used_bytes"])
    if limit_bytes <= 0 or float(sample["pct"]) < settings.redis_image_cache_trim_high_pct:
        return sample

    from services.cache import IMAGE_CACHE_TTLS
    from worker.redis_memory import sample_redis_memory, trim_image_cache

    target_bytes = int(limit_bytes * settings.redis_image_cache_trim_target_pct / 100)
    try:
        trimmed = await trim_image_cache(redis, IMAGE_CACHE_TTLS, bytes_to_free=used_bytes - target_bytes)
    except Exception as exc:
        logger.warning("[memory_monitor] REDIS image cache trim failed: %s", exc)
        return sample

    logger.info(
        "[memory_monitor] REDIS image cache trimmed at %.1f%%: deleted %d keys, freed %.1f MB%s",
        float(sample["pct"]),
        int(trimmed["deleted_keys"]),
        int(trimmed["freed_bytes"]) / (1024 * 1024),
        " (scan truncated, continuing next run)" if trimmed["truncated"] else "",
    )
    return await sample_redis_memory(redis) or sample


async def _push_redis_memory_alert(status: str) -> None:
    """Surface a Redis memory alert in the UI. Never raises."""
    message = _REDIS_ALERT_MESSAGES.get(status)
    if message is None:
        return
    try:
        from services.cache import push_system_alert

        await push_system_alert(message)
    except Exception as exc:
        logger.warning("[memory_monitor] could not publish Redis alert: %s", exc)


async def _check_open_files() -> None:
    """Warn when the worker nears its open-file limit."""
    from core.config import settings
    from services.cache import push_system_alert
    from worker import open_files

    usage = open_files.sample()
    if usage is None:
        return
    pct = usage.used / usage.limit * 100
    if pct >= settings.open_files_alert_pct:
        logger.warning(
            "[memory_monitor] OPEN FILES HIGH: %d / %d (%.1f%%, threshold %.0f%%)",
            usage.used,
            usage.limit,
            pct,
            settings.open_files_alert_pct,
        )
        await push_system_alert("Worker is close to its open-file limit; restart it if downloads start to fail")


async def memory_monitor_job(ctx: dict) -> dict:
    """Cron: warn when worker or Redis memory crosses its alert threshold.

    Reads the worker's own cgroup v2 memory (the same figure ``docker stats``
    reports against the 2 GB limit) and logs a warning + emits an event when it
    crosses ``settings.memory_alert_pct``. Redis is sampled independently because
    it holds non-evictable control-plane state and must alert before maxmemory
    causes writes to fail. Replaces the external memory_monitor.sh + CSV with an
    in-app, log-visible alert. Before alerting on Redis it trims the oldest
    image-cache keys (ADR 0018), so the alert means trimming did not help.
    """
    from core.config import settings
    from worker import memory as _mem
    from worker.redis_memory import sample_redis_memory

    await _check_open_files()
    redis = ctx.get("redis")
    redis_sample = await _trim_image_cache_if_needed(redis, await sample_redis_memory(redis))
    redis_status = "unknown"
    if redis_sample is not None:
        redis_pct = float(redis_sample["pct"])
        redis_policy = str(redis_sample["policy"])
        redis_limit = int(redis_sample["limit_bytes"])
        if redis_limit <= 0:
            redis_status = "unbounded"
        elif redis_policy != "noeviction":
            redis_status = "unsafe_policy"
        else:
            redis_status = "high" if redis_pct >= settings.redis_memory_alert_pct else "ok"

        if redis_status != "ok":
            from core.events import EventType, emit_safe

            await emit_safe(
                EventType.SYSTEM_MEMORY_HIGH,
                resource_type="redis",
                used_mb=round(int(redis_sample["used_bytes"]) / (1024 * 1024), 1),
                limit_mb=round(int(redis_sample["limit_bytes"]) / (1024 * 1024), 1),
                pct=redis_pct,
                threshold_pct=settings.redis_memory_alert_pct,
                maxmemory_policy=redis_policy,
                evicted_keys=int(redis_sample["evicted_keys"]),
            )
            logger.warning(
                "[memory_monitor] REDIS %s: %.1f%% used (threshold %.0f%%, policy %s, evicted %d)",
                redis_status.upper(),
                redis_pct,
                settings.redis_memory_alert_pct,
                redis_policy,
                int(redis_sample["evicted_keys"]),
            )
            await _push_redis_memory_alert(redis_status)
    redis_is_alert = redis_status in {"high", "unbounded", "unsafe_policy"}

    mem = _mem.read_container_memory_detail()
    if mem is None:
        return {"status": "high" if redis_is_alert else "unknown", "redis_status": redis_status}

    # Alert on `anon`, not `current`: page cache counts toward memory.current
    # but is reclaimed under pressure rather than causing a kill, so an import
    # streaming image files pins `current` at 100% with no risk attached. Peak
    # is the kernel's own high-water mark, which is the only figure that
    # survives a spike between two samples.
    limit_bytes = mem.limit
    used_mb = mem.anon / (1024 * 1024)
    current_mb = mem.current / (1024 * 1024)
    peak_mb = None if mem.peak is None else mem.peak / (1024 * 1024)
    limit_mb = limit_bytes / (1024 * 1024)
    pct = mem.anon / limit_bytes * 100
    threshold = settings.memory_alert_pct

    # A kill the container survived leaves no trace in any level reading — the
    # kill frees the memory it was triggered by — but the kernel counts it.
    # First tick after a restart only seeds the baseline: the cgroup is fresh,
    # so its count says nothing about this run.
    oom_kills = await _check_oom_kills(ctx)

    # Refresh the crash marker with the newest sample. If this run is killed
    # outright, this is the last thing startup will have to go on.
    await record_memory_sample(ctx.get("redis"), anon_mb=round(used_mb, 1), pct=round(pct, 1))

    # DEBUG-only history recording (hardcoded switch, default off — see worker.memory).
    if _mem.MEMORY_HISTORY_ENABLED:
        samples = [("worker", round(used_mb, 1), round(limit_mb, 1), round(pct, 1))]
        host = _mem.read_host_memory()
        if host is not None:
            h_used, h_total = host
            samples.append(
                (
                    "host",
                    round(h_used / (1024 * 1024), 1),
                    round(h_total / (1024 * 1024), 1),
                    round(h_used / h_total * 100, 1),
                )
            )
        await _mem.persist_memory_history(samples)

    if pct >= threshold:
        from core.events import EventType, emit_safe

        await emit_safe(
            EventType.SYSTEM_MEMORY_HIGH,
            resource_type="system",
            anon_mb=round(used_mb, 1),
            current_mb=round(current_mb, 1),
            peak_mb=None if peak_mb is None else round(peak_mb, 1),
            limit_mb=round(limit_mb, 1),
            pct=round(pct, 1),
            threshold_pct=threshold,
        )
        logger.warning(
            "[memory_monitor] HIGH: anon %.0f MB / %.0f MB (%.1f%%, threshold %.0f%%); current %.0f MB, peak %s",
            used_mb,
            limit_mb,
            pct,
            threshold,
            current_mb,
            "unknown" if peak_mb is None else f"{peak_mb:.0f} MB",
        )
        return {
            "status": "high",
            "pct": round(pct, 1),
            "anon_mb": round(used_mb, 1),
            "peak_mb": None if peak_mb is None else round(peak_mb, 1),
            "oom_kills": oom_kills,
            "redis_status": redis_status,
        }

    return {
        "status": "high" if redis_is_alert else "ok",
        "pct": round(pct, 1),
        "anon_mb": round(used_mb, 1),
        "peak_mb": None if peak_mb is None else round(peak_mb, 1),
        "oom_kills": oom_kills,
        "redis_status": redis_status,
    }
