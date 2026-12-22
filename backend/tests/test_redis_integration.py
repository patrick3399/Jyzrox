"""
Unit tests for core.redis_client — connection lifecycle and utility functions.

Covers:
- get_redis() raises RuntimeError when _redis is None
- get_redis() returns the Redis instance when initialised
- init_redis() caps command connections and keeps pub/sub on its own client
- close_redis() calls aclose() on the current Redis instance
- get_typed_download_delay() reads per-source typed delay; returns 0 when boosted
- publish_job_event() delegates to EventBus for known types; falls back to legacy channel for unknown types
- get_pubsub() returns a PubSub object from the Redis instance

Note: is_rate_limit_boosted(), get_download_delay(), get_image_concurrency(),
and DownloadSemaphore.get_limit() are already covered in test_rate_limits.py.
This file focuses on the connection-management functions and remaining helpers.

Implementation note on init_redis / close_redis:
  conftest.py replaces core.redis_client.init_redis and close_redis with
  AsyncMocks at session start so the test suite never connects to a real Redis
  server.  To test the actual implementations we temporarily stop those
  patches, run the test body against the real function, and then restart the
  patches so subsequent tests are unaffected.
"""

import asyncio
import contextlib
import json
import time
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redis import exceptions as redis_exceptions

import core.redis_client as mod


@contextmanager
def _real_redis_fns():
    """Context manager that briefly restores init_redis and close_redis to their
    original implementations by stopping the conftest-level patches."""
    import sys as _sys

    _cf = _sys.modules.get("conftest") or _sys.modules.get("tests.conftest")
    if _cf is None:
        raise RuntimeError("conftest module not found in sys.modules")
    _cf._redis_init_patch.stop()
    _cf._redis_close_patch.stop()
    try:
        yield
    finally:
        _cf._redis_init_patch.start()
        _cf._redis_close_patch.start()


# ---------------------------------------------------------------------------
# get_redis()
# ---------------------------------------------------------------------------


def test_get_redis_raises_when_not_initialized():
    """get_redis() must raise RuntimeError when _redis has not been set."""
    original = mod._redis
    mod._redis = None
    try:
        with pytest.raises(RuntimeError, match="not initialised"):
            mod.get_redis()
    finally:
        mod._redis = original


def test_get_redis_returns_instance_when_initialized():
    """get_redis() must return the exact Redis object stored in _redis."""
    original = mod._redis
    mock_redis = AsyncMock()
    mod._redis = mock_redis
    try:
        assert mod.get_redis() is mock_redis
    finally:
        mod._redis = original


# ---------------------------------------------------------------------------
# init_redis()
# ---------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def _fake_redis_server():
    """Loopback RESP server that counts how many clients are connected at once."""
    stats = {"live": 0, "peak": 0}

    async def serve(reader, writer):
        stats["live"] += 1
        stats["peak"] = max(stats["peak"], stats["live"])
        try:
            while header := await reader.readline():
                args = []
                for _ in range(int(header[1:])):
                    size = int((await reader.readline())[1:])
                    args.append((await reader.readexactly(size + 2))[:-2])
                await asyncio.sleep(0.002)
                if args[0].upper() == b"SUBSCRIBE":
                    writer.write(b"*3\r\n$9\r\nsubscribe\r\n$1\r\nx\r\n:1\r\n")
                elif args[0].upper() == b"GET":
                    writer.write(b"$1\r\nv\r\n")
                else:
                    writer.write(b"+OK\r\n")
                await writer.drain()
        except ConnectionError, asyncio.IncompleteReadError:
            pass
        finally:
            stats["live"] -= 1
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0, backlog=1024)
    try:
        yield f"redis://127.0.0.1:{server.sockets[0].getsockname()[1]}/0", stats
    finally:
        server.close()


@contextlib.asynccontextmanager
async def _initialised_redis(url: str):
    """Run the real init_redis()/close_redis() against `url`."""
    originals = (mod._redis, mod._pubsub_redis)
    try:
        with _real_redis_fns(), patch.object(mod.settings, "redis_url", url):
            await mod.init_redis()
            try:
                yield
            finally:
                await mod.close_redis()
    finally:
        mod._redis, mod._pubsub_redis = originals


async def test_redis_burst_above_cap_waits_instead_of_opening_one_connection_each():
    """Incident 2026-12-12: ~1000 concurrent reads opened ~1000 sockets that were never
    closed, and the worker sat at its 1024 file limit until restarted."""
    async with _fake_redis_server() as (url, stats), _initialised_redis(url):
        results = await asyncio.gather(*(mod.get_redis().get("k") for _ in range(300)))

    assert results == [b"v"] * 300
    assert stats["peak"] <= mod.REDIS_MAX_CONNECTIONS


async def test_open_pubsub_subscribers_do_not_consume_command_pool_slots():
    """Each WebSocket holds a subscription for its lifetime; enough of them must not
    leave ordinary commands waiting for a connection."""
    from core.redis_pubsub import get_pubsub

    async with _fake_redis_server() as (url, _), _initialised_redis(url):
        subscribers = [get_pubsub() for _ in range(mod.REDIS_MAX_CONNECTIONS + 1)]
        try:
            for pubsub in subscribers:
                await pubsub.subscribe("x")
            assert await asyncio.wait_for(mod.get_redis().get("k"), timeout=2) == b"v"
        finally:
            for pubsub in subscribers:
                await pubsub.aclose()


async def test_close_redis_disconnects_command_and_pubsub_connections():
    """Pools handed to a client are only closed when the client owns them."""
    from core.redis_pubsub import get_pubsub

    async with _fake_redis_server() as (url, stats):
        async with _initialised_redis(url):
            await mod.get_redis().get("k")
            pubsub = get_pubsub()
            await pubsub.subscribe("x")
            assert stats["live"] == 2
        for _ in range(100):
            if stats["live"] == 0:
                break
            await asyncio.sleep(0.01)
        assert stats["live"] == 0


# ---------------------------------------------------------------------------
# close_redis()
# ---------------------------------------------------------------------------


async def test_close_redis_calls_aclose_on_connection():
    """close_redis() must call aclose() on the stored Redis instance."""
    mock_redis = AsyncMock()
    original = mod._redis
    mod._redis = mock_redis
    try:
        with _real_redis_fns():
            await mod.close_redis()
        mock_redis.aclose.assert_awaited_once()
    finally:
        mod._redis = original


async def test_close_redis_is_noop_when_not_initialized():
    """close_redis() must not raise when _redis is None."""
    original = mod._redis
    mod._redis = None
    try:
        # Should complete without error
        await mod.close_redis()
    finally:
        mod._redis = original


# ---------------------------------------------------------------------------
# get_typed_download_delay()
# ---------------------------------------------------------------------------


async def test_get_typed_download_delay_reads_typed_key_from_redis():
    """get_typed_download_delay() must read {source}:{delay_type}_delay_ms and convert ms → s."""
    from core.redis_client import get_typed_download_delay

    mock_redis = AsyncMock()

    def _get(key):
        if key == "rate_limit:config:pixiv:page_delay_ms":
            return b"800"
        return None

    mock_redis.get = AsyncMock(side_effect=_get)

    with patch("core.redis_client.get_redis", return_value=mock_redis):
        result = await get_typed_download_delay("pixiv", "page", default_ms=0)

    assert result == pytest.approx(0.8)


async def test_get_typed_download_delay_returns_default_when_no_redis_key():
    """Returns default_ms / 1000 when no Redis key exists for the typed delay."""
    from core.redis_client import get_typed_download_delay

    mock_redis = AsyncMock()
    mock_redis.get = AsyncMock(return_value=None)

    with patch("core.redis_client.get_redis", return_value=mock_redis):
        result = await get_typed_download_delay("pixiv", "pagination", default_ms=1500)

    assert result == pytest.approx(1.5)


async def test_get_typed_download_delay_returns_zero_when_boosted():
    """Returns 0.0 when override boost mode is active, regardless of Redis delay value."""
    from core.redis_client import get_typed_download_delay

    mock_redis = AsyncMock()

    def _get(key):
        if key == "rate_limit:override:unlocked":
            return b"1"
        if "delay_ms" in key:
            return b"3000"
        return None

    mock_redis.get = AsyncMock(side_effect=_get)

    with patch("core.redis_client.get_redis", return_value=mock_redis):
        result = await get_typed_download_delay("pixiv", "illust", default_ms=500)

    assert result == 0.0


async def test_get_typed_download_delay_falls_back_to_default_on_invalid_value():
    """Returns default_ms / 1000 when the Redis value cannot be parsed as int."""
    from core.redis_client import get_typed_download_delay

    mock_redis = AsyncMock()

    def _get(key):
        if key == "rate_limit:config:ehentai:page_delay_ms":
            return b"not_a_number"
        return None

    mock_redis.get = AsyncMock(side_effect=_get)

    with patch("core.redis_client.get_redis", return_value=mock_redis):
        result = await get_typed_download_delay("ehentai", "page", default_ms=2000)

    assert result == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# publish_job_event()
# ---------------------------------------------------------------------------


async def test_publish_job_event_delegates_job_update_to_event_bus():
    """publish_job_event() with type=job_update must delegate to EventBus pipeline,
    publishing to events:download.completed and events:all channels."""
    from unittest.mock import MagicMock

    from core.redis_client import publish_job_event

    mock_redis = AsyncMock()
    mock_pipe = AsyncMock()
    mock_redis.pipeline = MagicMock(return_value=mock_pipe)
    mock_pipe.publish = MagicMock(return_value=mock_pipe)
    mock_pipe.lpush = MagicMock(return_value=mock_pipe)
    mock_pipe.ltrim = MagicMock(return_value=mock_pipe)
    mock_pipe.execute = AsyncMock(return_value=[1, 1, 1, True])

    with patch("core.redis_client.get_redis", return_value=mock_redis):
        await publish_job_event({"type": "job_update", "job_id": "abc123", "status": "done"})

    # EventBus uses a pipeline — verify publish calls were made
    mock_redis.pipeline.assert_called_once_with(transaction=False)
    publish_calls = mock_pipe.publish.call_args_list
    channels = [call.args[0] for call in publish_calls]
    assert "events:download.completed" in channels
    assert "events:all" in channels

    # Verify the payload includes the job_id as resource_id
    payloads = [json.loads(call.args[1]) for call in publish_calls]
    resource_ids = [p.get("resource_id") for p in payloads]
    assert "abc123" in resource_ids


async def test_publish_subscription_event_preserves_job_id():
    """The legacy producer bridge must not drop job_id before EventBus/WS."""
    from unittest.mock import MagicMock

    from core.redis_client import publish_job_event

    mock_redis = AsyncMock()
    mock_pipe = AsyncMock()
    mock_redis.pipeline = MagicMock(return_value=mock_pipe)
    mock_pipe.publish = MagicMock(return_value=mock_pipe)
    mock_pipe.lpush = MagicMock(return_value=mock_pipe)
    mock_pipe.ltrim = MagicMock(return_value=mock_pipe)
    mock_pipe.execute = AsyncMock(return_value=[1, 1, 1])

    with patch("core.redis_client.get_redis", return_value=mock_redis):
        await publish_job_event(
            {
                "type": "subscription_checked",
                "sub_id": 42,
                "status": "completed",
                "job_id": "job-999",
                "new_works": 2,
            }
        )

    payloads = [json.loads(call.args[1]) for call in mock_pipe.publish.call_args_list]
    event = next(payload for payload in payloads if payload["event_type"] == "subscription.checked")
    assert event["data"]["job_id"] == "job-999"


async def test_publish_job_event_unknown_type_falls_back_to_download_events_channel():
    """publish_job_event() with an unknown type must fall back to publishing directly
    to the legacy download:events channel."""
    from core.redis_client import publish_job_event

    mock_redis = AsyncMock()
    mock_redis.publish = AsyncMock(return_value=1)

    with patch("core.redis_client.get_redis", return_value=mock_redis):
        await publish_job_event({"job_id": "abc123", "status": "done"})

    mock_redis.publish.assert_awaited_once()
    call_args = mock_redis.publish.call_args[0]
    assert call_args[0] == "download:events"
    published = json.loads(call_args[1])
    assert published["job_id"] == "abc123"
    assert published["status"] == "done"


async def test_publish_job_event_does_not_raise_when_redis_errors():
    """publish_job_event() must silently swallow exceptions from Redis pipeline failure."""
    from core.redis_client import publish_job_event

    mock_redis = AsyncMock()
    mock_redis.pipeline = MagicMock(side_effect=ConnectionError("Redis down"))
    mock_redis.publish = AsyncMock(side_effect=ConnectionError("Redis down"))

    with patch("core.redis_client.get_redis", return_value=mock_redis):
        # Should not raise
        await publish_job_event({"type": "job_update", "job_id": "xyz", "status": "running"})


# ---------------------------------------------------------------------------
# get_pubsub()
# ---------------------------------------------------------------------------


def test_get_pubsub_returns_pubsub_from_the_dedicated_client():
    """get_pubsub() must use the pub/sub client, not the capped command client."""
    from core.redis_client import get_pubsub

    mock_pubsub = object()
    pubsub_client = MagicMock()
    pubsub_client.pubsub.return_value = mock_pubsub

    with patch.object(mod, "_pubsub_redis", pubsub_client):
        assert get_pubsub() is mock_pubsub


def test_get_pubsub_raises_when_not_initialized():
    from core.redis_client import get_pubsub

    with patch.object(mod, "_pubsub_redis", None), pytest.raises(RuntimeError, match="not initialised"):
        get_pubsub()


# ---------------------------------------------------------------------------
# TestEhSemaphore
# ---------------------------------------------------------------------------


class _FakeEhRedis:
    """In-memory stand-in for the Redis calls EhSemaphore makes.

    Speaks both the lease protocol (``eval`` of the acquire script, ``zrem``) and
    the INCR/DECR counter it replaced, so the leak regressions below fail against
    the counter. The acquire script is emulated in Python here; its Lua is run
    against a real Redis when the change is deployed.
    """

    def __init__(self, config: dict[str, bytes] | None = None) -> None:
        self.config = config or {}
        self.counter = 0
        self.leases: dict[str, float] = {}
        self.fail_release = False
        self.get_calls: list[str] = []

    async def get(self, key):
        self.get_calls.append(key)
        return self.config.get(key)

    async def incr(self, key):
        self.counter += 1
        return self.counter

    async def decr(self, key):
        if self.fail_release:
            raise redis_exceptions.ConnectionError("connection lost")
        self.counter -= 1
        return self.counter

    async def eval(self, script, numkeys, key, max_count, token, now, expires, ttl):
        now_f = float(now)
        # ZREMRANGEBYSCORE key -inf now
        self.leases = {t: exp for t, exp in self.leases.items() if exp > now_f}
        if len(self.leases) < int(max_count):
            self.leases[token] = float(expires)
            return 1
        return 0

    async def zrem(self, key, token):
        if self.fail_release:
            raise redis_exceptions.ConnectionError("connection lost")
        return 1 if self.leases.pop(token, None) is not None else 0


@contextmanager
def _eh_semaphore(fake: _FakeEhRedis, *, max_concurrency: int = 1, acquire_timeout: int = 0):
    from core.redis_client import EhSemaphore

    with patch("core.redis_client.get_redis", return_value=fake):
        with patch("core.redis_client.settings") as mock_settings:
            mock_settings.eh_max_concurrency = max_concurrency
            mock_settings.eh_acquire_timeout = acquire_timeout
            yield EhSemaphore()


def _lease_seconds() -> float:
    from core.redis_client import EhSemaphore

    return getattr(EhSemaphore, "LEASE_SECONDS", 120)


class TestEhSemaphore:
    async def test_eh_semaphore_slot_of_holder_killed_mid_request_frees_after_lease(self):
        """A holder whose process dies mid-request (a deploy restarting the API)
        never runs its release. Its slot must come back once the lease lapses.

        Regression: the INCR/DECR counter had no owner or expiry, so every holder
        killed mid-request leaked its slot for good — production sat at 6 of 8
        slots taken with no EH traffic at all.
        """
        fake = _FakeEhRedis()
        with _eh_semaphore(fake) as sem:
            killed = sem.acquire()
            await killed.__aenter__()  # never exited: the process died here

            later = time.time() + _lease_seconds() + 1
            with patch("core.redis_client.time.time", return_value=later):
                async with sem.acquire():
                    pass  # must not raise TimeoutError

    async def test_eh_semaphore_slot_frees_after_lease_when_release_hits_redis_error(self):
        """A release lost to a Redis error must not hold the slot forever, and
        must not surface as the request's own error."""
        fake = _FakeEhRedis()
        with _eh_semaphore(fake) as sem:
            fake.fail_release = True
            # The counter implementation let the release error escape here.
            with contextlib.suppress(redis_exceptions.ConnectionError):
                async with sem.acquire():
                    pass
            fake.fail_release = False

            later = time.time() + _lease_seconds() + 1
            with patch("core.redis_client.time.time", return_value=later):
                async with sem.acquire():
                    pass  # must not raise TimeoutError

    async def test_eh_semaphore_release_error_is_not_raised_to_the_request(self):
        fake = _FakeEhRedis()
        with _eh_semaphore(fake) as sem:
            fake.fail_release = True
            async with sem.acquire():
                pass  # the lease expires on its own; the request already succeeded

    async def test_eh_semaphore_live_lease_still_blocks_when_full(self):
        """Expiry only frees abandoned slots: within the lease the limit holds."""
        fake = _FakeEhRedis()
        with _eh_semaphore(fake) as sem:
            holder = sem.acquire()
            await holder.__aenter__()

            with pytest.raises(TimeoutError, match="EH semaphore"):
                async with sem.acquire():
                    pass

            await holder.__aexit__(None, None, None)
            async with sem.acquire():
                pass  # released normally: the slot is free again

    async def test_eh_semaphore_release_frees_only_its_own_slot(self):
        fake = _FakeEhRedis()
        with _eh_semaphore(fake, max_concurrency=2) as sem:
            first = sem.acquire()
            second = sem.acquire()
            await first.__aenter__()
            await second.__aenter__()

            await first.__aexit__(None, None, None)

            assert len(fake.leases) == 1
            await second.__aexit__(None, None, None)
            assert fake.leases == {}

    async def test_eh_semaphore_timeout_raises_timeout_error_when_full(self):
        fake = _FakeEhRedis()
        with _eh_semaphore(fake, max_concurrency=0) as sem:
            with pytest.raises(TimeoutError, match="EH semaphore"):
                async with sem.acquire():
                    pass

    async def test_concurrency_limit_read_from_browse_concurrency_redis_key(self):
        """acquire() reads its limit from rate_limit:config:ehentai:browse_concurrency
        (the reader/interactive key), overriding settings.eh_max_concurrency."""
        fake = _FakeEhRedis({"rate_limit:config:ehentai:browse_concurrency": b"3"})
        with _eh_semaphore(fake, max_concurrency=1) as sem:
            holders = [sem.acquire() for _ in range(3)]
            for holder in holders:
                await holder.__aenter__()  # 3 slots: the Redis key, not settings' 1

            with pytest.raises(TimeoutError):
                async with sem.acquire():
                    pass

    async def test_acquire_reads_browse_concurrency_key_and_ignores_download_concurrency_key(self):
        """EhSemaphore must key off ehentai:browse_concurrency and must NOT also read
        (or be limited by) ehentai:concurrency — DownloadSemaphore's key.

        Sharing that key previously coupled the interactive reader's throughput to
        background download job concurrency, which is the wrong bottleneck.
        """
        fake = _FakeEhRedis(
            {
                "rate_limit:config:ehentai:browse_concurrency": b"5",
                # DownloadSemaphore's key. Were it read (or min'd in), the third
                # holder below would time out instead of acquiring.
                "rate_limit:config:ehentai:concurrency": b"1",
            }
        )
        with _eh_semaphore(fake, max_concurrency=2) as sem:
            for _ in range(3):
                await sem.acquire().__aenter__()

        assert "rate_limit:config:ehentai:concurrency" not in fake.get_calls

    async def test_default_concurrency_fallback_when_no_redis_key(self):
        """acquire() uses settings.eh_max_concurrency when no Redis key is set."""
        fake = _FakeEhRedis()
        with _eh_semaphore(fake, max_concurrency=2) as sem:
            await sem.acquire().__aenter__()
            await sem.acquire().__aenter__()
            with pytest.raises(TimeoutError):
                async with sem.acquire():
                    pass


# ---------------------------------------------------------------------------
# TestDownloadSemaphoreAcquire
# ---------------------------------------------------------------------------


class TestDownloadSemaphoreAcquire:
    async def test_acquire_success_returns_nonnegative_wait_time(self):
        """acquire() returns elapsed wait time (≥ 0) when slot is immediately available."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("ehentai")
        mock_redis = AsyncMock()
        mock_redis.eval = AsyncMock(return_value=1)  # Lua returns 1 = acquired

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            with patch("core.events.emit_safe", new_callable=AsyncMock):
                wait_time = await sem.acquire("job-001")

        assert isinstance(wait_time, float)
        assert wait_time >= 0

    async def test_acquire_timeout_raises_timeout_error(self):
        """acquire() raises TimeoutError when slot never becomes available."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("ehentai")
        mock_redis = AsyncMock()
        mock_redis.eval = AsyncMock(return_value=0)  # never acquired

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            with pytest.raises(TimeoutError, match="Download semaphore"):
                await sem.acquire("job-timeout", timeout=0)

    async def test_acquire_emits_semaphore_changed_event(self):
        """acquire() emits SEMAPHORE_CHANGED event with action=acquire on success."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("pixiv")
        mock_redis = AsyncMock()
        mock_redis.eval = AsyncMock(return_value=1)

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            with patch("core.events.emit_safe", new_callable=AsyncMock) as mock_emit:
                await sem.acquire("job-emit")

        mock_emit.assert_awaited_once()
        call_kwargs = mock_emit.call_args[1]
        assert call_kwargs.get("action") == "acquire"
        assert call_kwargs.get("job_id") == "job-emit"


# ---------------------------------------------------------------------------
# TestDownloadSemaphoreRelease
# ---------------------------------------------------------------------------


class TestDownloadSemaphoreRelease:
    async def test_release_calls_zrem_with_correct_key_and_job(self):
        """release() removes the job from the sorted set via ZREM."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("ehentai")
        mock_redis = AsyncMock()
        mock_redis.zrem = AsyncMock(return_value=1)

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            with patch("core.events.emit_safe", new_callable=AsyncMock):
                await sem.release("job-zrem")

        mock_redis.zrem.assert_awaited_once_with(sem._key, "job-zrem")

    async def test_release_emits_semaphore_changed_event(self):
        """release() emits SEMAPHORE_CHANGED event with action=release."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("gallery_dl")
        mock_redis = AsyncMock()
        mock_redis.zrem = AsyncMock(return_value=1)

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            with patch("core.events.emit_safe", new_callable=AsyncMock) as mock_emit:
                await sem.release("job-release-emit")

        mock_emit.assert_awaited_once()
        call_kwargs = mock_emit.call_args[1]
        assert call_kwargs.get("action") == "release"
        assert call_kwargs.get("job_id") == "job-release-emit"


# ---------------------------------------------------------------------------
# TestDownloadSemaphoreHeartbeat
# ---------------------------------------------------------------------------


class TestDownloadSemaphoreHeartbeat:
    async def test_heartbeat_returns_true_when_job_exists_in_set(self):
        """heartbeat() returns True when Lua script finds the job in the sorted set."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("ehentai")
        mock_redis = AsyncMock()
        mock_redis.eval = AsyncMock(return_value=1)  # job exists

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            result = await sem.heartbeat("job-alive")

        assert result is True

    async def test_heartbeat_returns_false_when_job_was_evicted(self):
        """heartbeat() returns False when Lua script finds job was evicted."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("ehentai")
        mock_redis = AsyncMock()
        mock_redis.eval = AsyncMock(return_value=0)  # job not found

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            result = await sem.heartbeat("job-evicted")

        assert result is False


# ---------------------------------------------------------------------------
# TestDownloadSemaphoreGetAllActive
# ---------------------------------------------------------------------------


class TestDownloadSemaphoreGetAllActive:
    async def test_returns_empty_dict_when_no_keys_exist(self):
        """get_all_active() returns {} when scan finds no download:sem:* keys."""
        from core.redis_client import DownloadSemaphore

        mock_redis = AsyncMock()
        mock_redis.scan = AsyncMock(return_value=(0, []))  # no keys

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            result = await DownloadSemaphore.get_all_active()

        assert result == {}

    async def test_returns_usage_info_for_multiple_sources(self):
        """get_all_active() returns {source: {used, max}} for each active key."""
        from core.redis_client import DownloadSemaphore

        mock_redis = AsyncMock()
        mock_redis.scan = AsyncMock(return_value=(0, [b"download:sem:ehentai", b"download:sem:pixiv"]))

        mock_pipe = MagicMock()
        mock_pipe.execute = AsyncMock(return_value=[1, 2, None, 0, 1, b"3"])
        # ehentai: used=2, limit=None (default 2); pixiv: used=1, limit=b"3"
        mock_redis.pipeline = MagicMock(return_value=mock_pipe)

        with patch("core.redis_semaphores.get_redis", return_value=mock_redis):
            result = await DownloadSemaphore.get_all_active()

        assert "ehentai" in result
        assert result["ehentai"]["used"] == 2
        assert result["ehentai"]["max"] == 2  # default from _LIMITS
        assert "pixiv" in result
        assert result["pixiv"]["used"] == 1
        assert result["pixiv"]["max"] == 3  # from Redis value b"3"
        assert mock_pipe.zremrangebyscore.call_count == 2


# ---------------------------------------------------------------------------
# TestDownloadSemaphoreAcquireCtx
# ---------------------------------------------------------------------------


class TestDownloadSemaphoreAcquireCtx:
    async def test_acquire_ctx_calls_acquire_and_release_on_normal_exit(self):
        """acquire_ctx() calls acquire() then release() on clean exit."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("ehentai")
        sem.acquire = AsyncMock(return_value=0.0)
        sem.release = AsyncMock()

        async with sem.acquire_ctx("job-ctx"):
            pass

        sem.acquire.assert_awaited_once_with("job-ctx")
        sem.release.assert_awaited_once_with("job-ctx")

    async def test_acquire_ctx_releases_even_when_exception_raised(self):
        """acquire_ctx() calls release() in finally even when body raises."""
        from core.redis_client import DownloadSemaphore

        sem = DownloadSemaphore("ehentai")
        sem.acquire = AsyncMock(return_value=0.0)
        sem.release = AsyncMock()

        with pytest.raises(ValueError):
            async with sem.acquire_ctx("job-exc"):
                raise ValueError("body error")

        sem.release.assert_awaited_once_with("job-exc")
