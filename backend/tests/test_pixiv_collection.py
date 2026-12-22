"""Focused regression tests for Pixiv author collection discovery."""

from datetime import UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from worker.helpers import enqueue_download_job
from worker.pixiv_collection import _discover, _published_at


@pytest.fixture(autouse=True)
def _no_pagination_delay():
    with patch("worker.pixiv_collection.get_typed_download_delay", new_callable=AsyncMock, return_value=0) as delay:
        yield delay


class _Client:
    def __init__(self, pages: dict[int, dict]):
        self.pages = pages
        self.calls: list[int] = []

    async def user_illusts(self, user_id: int, *, type: str | None = "illust", offset: int = 0):
        assert user_id == 1960050
        assert type is None
        self.calls.append(offset)
        return self.pages[offset]


@pytest.mark.asyncio
async def test_discover_full_catalogue_is_newest_first_and_exhaustive():
    client = _Client(
        {
            0: {"illusts": [{"id": 30}, {"id": 20}], "next_offset": 2},
            2: {"illusts": [{"id": 10}], "next_offset": None},
        }
    )

    works, exhaustive = await _discover(client, 1960050, stop_at=None)

    assert [work["id"] for work in works] == [30, 20, 10]
    assert exhaustive is True
    assert client.calls == [0, 2]


@pytest.mark.asyncio
async def test_incremental_discovery_stops_at_last_known_without_redownloading_it():
    client = _Client({0: {"illusts": [{"id": 30}, {"id": 20}, {"id": 10}], "next_offset": 3}})

    works, exhaustive = await _discover(client, 1960050, stop_at="20")

    assert [work["id"] for work in works] == [30]
    assert exhaustive is False
    assert client.calls == [0]


def test_published_at_normalizes_naive_pixiv_timestamp_to_utc():
    value = _published_at({"create_date": "2026-07-13T12:34:56"})

    assert value is not None
    assert value.tzinfo == UTC


def test_published_at_rejects_invalid_timestamp():
    assert _published_at({"create_date": "not-a-date"}) is None


@pytest.mark.asyncio
async def test_collection_retry_keeps_specialized_worker_route():
    job = SimpleNamespace(
        id="job-id",
        url="https://www.pixiv.net/users/1960050",
        user_id=7,
        subscription_id=9,
        options={"pixiv_collection": True, "full_reconcile": True},
    )
    enqueue = AsyncMock()
    with patch("core.queue.enqueue", enqueue):
        await enqueue_download_job(job, "retry:job-id:1")

    enqueue.assert_awaited_once_with(
        "pixiv_collection_job",
        _job_id="retry:job-id:1",
        _timeout=86400,
        user_id=1960050,
        owner_user_id=7,
        db_job_id="job-id",
        full_reconcile=True,
        subscription_id=9,
    )


@pytest.mark.asyncio
async def test_discover_waits_the_configured_pagination_delay_between_pages(_no_pagination_delay):
    """Author catalogue paging used to burst with sleep(0); it must honour the pixiv pagination delay."""
    client = _Client(
        {
            0: {"illusts": [{"id": 30}], "next_offset": 1},
            1: {"illusts": [{"id": 20}], "next_offset": 2},
            2: {"illusts": [{"id": 10}], "next_offset": None},
        }
    )

    await _discover(client, 1960050, stop_at=None)

    assert _no_pagination_delay.await_count == 2
    _no_pagination_delay.assert_awaited_with("pixiv", "pagination", 1000)


@pytest.mark.asyncio
async def test_discover_propagates_rate_limit_instead_of_returning_a_partial_catalogue():
    from services.pixiv_client import PixivRateLimitError

    class _Throttled(_Client):
        async def user_illusts(self, user_id, *, type=None, offset=0):
            if offset:
                raise PixivRateLimitError(60)
            return {"illusts": [{"id": 30}], "next_offset": 1}

    with pytest.raises(PixivRateLimitError):
        await _discover(_Throttled({}), 1960050, stop_at=None)


async def _author_gallery(db_session, *, download_status: str, item_ids: list[str]):
    from datetime import datetime

    from db.models import Gallery, GallerySourceItem

    gallery = Gallery(
        source="pixiv",
        source_id="user:2587756",
        title="author",
        created_by_user_id=1,
        download_status=download_status,
    )
    db_session.add(gallery)
    await db_session.flush()
    # Newest first, as a newest-first sync that died part-way leaves them.
    for position, item_id in enumerate(item_ids, start=1):
        db_session.add(
            GallerySourceItem(
                gallery_id=gallery.id,
                source_item_id=f"pixiv:{item_id}",
                source_position=position,
                published_at=datetime(2026, 10, 30 - position, tzinfo=UTC),
            )
        )
    await db_session.commit()
    return gallery


@pytest.mark.asyncio
async def test_incremental_anchor_after_partial_sync_is_none_so_older_works_are_backfilled(db_session):
    """A sync that died at 370/547 keeps only the newest works. Anchoring the
    next incremental run on the newest one stops discovery immediately, skips
    the ~175 older works forever and then marks the gallery complete."""
    from worker.pixiv_collection import _gallery_resume_anchor

    await _author_gallery(db_session, download_status="partial", item_ids=["300", "200"])

    assert await _gallery_resume_anchor(db_session, user_id=2587756, owner_user_id=1) is None


@pytest.mark.asyncio
async def test_incremental_anchor_after_complete_sync_is_the_newest_work(db_session):
    from worker.pixiv_collection import _gallery_resume_anchor

    await _author_gallery(db_session, download_status="complete", item_ids=["300", "200"])

    assert await _gallery_resume_anchor(db_session, user_id=2587756, owner_user_id=1) == "300"


@pytest.mark.asyncio
async def test_author_collection_gallery_is_created_uncategorized_not_with_source_name():
    """The source name "pixiv" is not a gallery category; a new author gallery stays uncategorized."""
    from contextlib import asynccontextmanager

    from worker.pixiv_collection import pixiv_collection_job

    created = []

    class _Importer:
        def __init__(self, *_args):
            self.skipped_trashed = True  # stop right after the gallery upsert
            self.gallery_id = None

        async def ensure_gallery_from_import_data(self, data):
            created.append(data)

    class _PixivClient:
        def __init__(self, _token):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def user_detail(self, _user_id):
            return {"name": "Some Artist"}

    @asynccontextmanager
    async def _session():
        yield SimpleNamespace()

    redis = SimpleNamespace(set=AsyncMock(return_value=True), get=AsyncMock(return_value=None), delete=AsyncMock())
    with (
        patch("worker.pixiv_collection.get_credential", AsyncMock(return_value="token")),
        patch("worker.pixiv_collection._set_job_status", AsyncMock()),
        patch("worker.pixiv_collection.PixivClient", _PixivClient),
        patch("worker.pixiv_collection.AsyncSessionLocal", _session),
        patch("worker.pixiv_collection._gallery_resume_anchor", AsyncMock(return_value=None)),
        patch("worker.pixiv_collection._discover", AsyncMock(return_value=([], True))),
        patch("worker.pixiv_collection.ProgressiveImporter", _Importer),
    ):
        await pixiv_collection_job(
            {"redis": redis},
            user_id=1960050,
            owner_user_id=7,
            db_job_id="00000000-0000-0000-0000-000000000001",
        )

    assert len(created) == 1
    assert created[0].source == "pixiv"
    assert created[0].source_id == "user:1960050"
    assert created[0].category == ""


def _lock_redis(*, acquired: bool, holder: str | None):
    stored = holder.encode() if holder is not None else None
    return SimpleNamespace(
        set=AsyncMock(return_value=acquired),
        get=AsyncMock(return_value=stored),
        delete=AsyncMock(),
    )


async def _run_collection_job(redis, set_status: AsyncMock, credential: AsyncMock | None = None):
    from contextlib import asynccontextmanager

    from worker.pixiv_collection import pixiv_collection_job

    @asynccontextmanager
    async def _session():
        yield SimpleNamespace()

    with (
        patch("worker.pixiv_collection.get_credential", credential or AsyncMock(return_value="token")),
        patch("worker.pixiv_collection._set_job_status", set_status),
        patch("worker.pixiv_collection.AsyncSessionLocal", _session),
        patch("worker.pixiv_collection.PixivClient", side_effect=AssertionError("must not sync")),
    ):
        return await pixiv_collection_job(
            {"redis": redis},
            user_id=4270386,
            owner_user_id=7,
            db_job_id=_JOB_ID,
        )


_JOB_ID = "00000000-0000-0000-0000-0000000000aa"


@pytest.mark.asyncio
async def test_duplicate_delivery_of_the_running_sync_leaves_its_row_untouched():
    """The author lock is held by this same job: another delivery of it is
    already syncing. Marking the shared row failed hid a live download."""
    redis = _lock_redis(acquired=False, holder=_JOB_ID)
    set_status = AsyncMock(return_value=True)

    result = await _run_collection_job(redis, set_status)

    assert result["status"] == "ignored"
    set_status.assert_not_awaited()
    redis.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_lock_held_by_another_job_fails_only_a_row_that_is_still_queued():
    redis = _lock_redis(acquired=False, holder="00000000-0000-0000-0000-0000000000bb")
    set_status = AsyncMock(return_value=True)

    result = await _run_collection_job(redis, set_status)

    assert result["status"] == "failed"
    set_status.assert_awaited_once_with(
        _JOB_ID, "failed", "Author collection sync already active", required_current_status="queued"
    )
    redis.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_delivery_for_a_row_no_longer_queued_does_not_run_or_rewrite_it():
    """A late duplicate (the row is already running, done or cancelled) must not
    claim the row or re-run the sync; it gives the lock back."""
    redis = _lock_redis(acquired=True, holder=_JOB_ID)
    set_status = AsyncMock(return_value=False)
    credential = AsyncMock(return_value="token")

    result = await _run_collection_job(redis, set_status, credential)

    assert result["status"] == "ignored"
    set_status.assert_awaited_once_with(_JOB_ID, "running", required_current_status="queued")
    credential.assert_not_awaited()
    redis.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_credentials_release_the_author_lock():
    redis = _lock_redis(acquired=True, holder=_JOB_ID)
    set_status = AsyncMock(return_value=True)

    result = await _run_collection_job(redis, set_status, AsyncMock(return_value=None))

    assert result["status"] == "failed"
    set_status.assert_any_await(_JOB_ID, "failed", "Pixiv credentials not configured")
    redis.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_collection_outcome_event_does_not_duplicate_the_job_activity_row():
    """_set_job_status already records the outcome; the collection event only refreshes the UI."""
    redis = _lock_redis(acquired=True, holder=_JOB_ID)
    set_status = AsyncMock(return_value=True)
    emitted = AsyncMock()

    with (
        patch("worker.pixiv_collection.read_stop_intent", AsyncMock(return_value=None)),
        patch("worker.pixiv_collection.ProgressiveImporter", return_value=MagicMock(gallery_id=None)),
        patch("core.events.event_bus.emit", emitted),
    ):
        # PixivClient raises in this harness, so the run ends on the failure path.
        result = await _run_collection_job(redis, set_status)

    assert result["status"] == "failed"
    set_status.assert_any_await(_JOB_ID, "failed", "must not sync")
    assert [(e.args[0].event_type.value, e.args[0].persist) for e in emitted.await_args_list] == [
        ("download.failed", False)
    ]
