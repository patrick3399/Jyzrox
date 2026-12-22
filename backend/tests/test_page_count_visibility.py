"""``galleries.pages`` counts active images in every path that recomputes it.

Hiding an image already lowers ``pages`` (services/library_image_visibility.py), so
a later repair that counts all rows would silently raise it again.
"""

import importlib
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event, select

from db.models import Blob, DownloadJob, Gallery, Image

steps = importlib.import_module("worker.startup")


@pytest.fixture
def seed(db_session_factory):
    async def _seed(visibilities: list[str], **gallery) -> int:
        async with db_session_factory() as session:
            row = Gallery(source="test", source_id="pages", title="t", tags_array=[], **gallery)
            session.add(row)
            await session.flush()
            for page, visibility in enumerate(visibilities, start=1):
                sha = f"{page:064d}"
                session.add(Blob(sha256=sha, file_size=1, extension=".jpg", ref_count=1))
                await session.flush()
                session.add(
                    Image(
                        gallery_id=row.id,
                        page_num=page,
                        filename=f"{page}.jpg",
                        blob_sha256=sha,
                        visibility=visibility,
                    )
                )
            await session.commit()
            return row.id

    return _seed


async def _gallery(factory, gallery_id: int) -> Gallery | None:
    async with factory() as session:
        return await session.get(Gallery, gallery_id)


async def test_startup_recovery_of_running_job_with_hidden_image_counts_only_active_pages(db_session_factory, seed):
    gallery_id = await seed(["active", "user_hidden", "active"], download_status="downloading", pages=0)
    async with db_session_factory() as session:
        session.add(
            DownloadJob(id=uuid.uuid4(), url="https://x.test/1", source="test", status="running", gallery_id=gallery_id)
        )
        await session.commit()

    counts = {"running_retried": 0, "running_failed": 0, "stop_finalized": 0}
    with patch.object(steps, "enqueue_download_job", AsyncMock()):
        async with db_session_factory() as session:
            await steps._recover_running(session, AsyncMock(), "auto_retry", counts)

    gallery = await _gallery(db_session_factory, gallery_id)
    assert (gallery.download_status, gallery.pages) == ("partial", 2)


def _files_present(*present: int):
    """Stand-in for ``_probe_pages``: which pages still have their file; all have thumbnails."""

    async def probe(images):
        return [(image.page_num in present, True) for image in images]

    return probe


def _any_to_in(conn, cursor, statement, parameters, context, executemany):
    """SQLite has no ``= ANY(array)``."""
    if "= ANY(?)" in statement:
        ids = parameters[0]
        return statement.replace("= ANY(?)", f"IN ({', '.join('?' * len(ids))})"), tuple(ids)
    return statement, parameters


@pytest.fixture
def library_rescan(db_engine, db_session_factory, mock_redis):
    event.listen(db_engine.sync_engine, "before_cursor_execute", _any_to_in, retval=True)

    async def _run(*present: int) -> None:
        from worker.scan import rescan_library_job

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", db_session_factory),
            patch("worker.scan_rescan_library._probe_pages", _files_present(*present)),
            patch("worker.scan_rescan_library.cleanup_unreferenced_thumbnails", AsyncMock(return_value=set())),
            patch("core.watcher.watcher_instance", None),
            patch("core.queue.enqueue", AsyncMock()),
        ):
            await rescan_library_job({"redis": mock_redis})

    return _run


@pytest.fixture
def gallery_rescan(db_session_factory, mock_redis, tmp_path):
    async def _run(gallery_id: int, *present: int) -> dict:
        from worker.scan import rescan_gallery_job

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", db_session_factory),
            patch("worker.scan_rescan_gallery._probe_pages", _files_present(*present)),
            patch("worker.scan_rescan_gallery.cleanup_unreferenced_thumbnails", AsyncMock(return_value=set())),
            patch("worker.scan_rescan_gallery.library_dir", return_value=tmp_path / "none"),
            patch("core.queue.enqueue", AsyncMock()),
        ):
            return await rescan_gallery_job({"redis": mock_redis}, gallery_id=gallery_id)

    return _run


async def _rows(factory, gallery_id: int) -> list[int]:
    async with factory() as session:
        stmt = select(Image.page_num).where(Image.gallery_id == gallery_id).order_by(Image.page_num)
        return list((await session.execute(stmt)).scalars())


async def test_library_rescan_removing_a_file_with_hidden_image_counts_only_active_pages(
    db_session_factory, seed, library_rescan
):
    gallery_id = await seed(["active", "user_hidden", "active", "active"], download_status="complete", pages=3)
    await library_rescan(1, 2, 3)

    assert (await _gallery(db_session_factory, gallery_id)).pages == 2


async def test_library_rescan_with_only_hidden_images_left_is_not_marked_missing(
    db_session_factory, seed, library_rescan
):
    """Zero visible pages is not zero files: the hidden image can still be restored."""
    gallery_id = await seed(["active", "user_hidden"], download_status="complete", pages=1)
    await library_rescan(2)

    gallery = await _gallery(db_session_factory, gallery_id)
    assert (gallery.pages, gallery.download_status) == (0, "complete")


async def test_gallery_rescan_with_hidden_image_counts_only_active_pages(db_session_factory, seed, gallery_rescan):
    gallery_id = await seed(["active", "user_hidden", "active"], download_status="complete", pages=2)
    result = await gallery_rescan(gallery_id, 1, 2, 3)

    assert result["pages"] == 2
    assert (await _gallery(db_session_factory, gallery_id)).pages == 2


async def test_gallery_rescan_with_only_hidden_images_left_keeps_gallery_and_status(
    db_session_factory, seed, gallery_rescan
):
    gallery_id = await seed(["active", "user_hidden"], download_status="complete", pages=1)
    await gallery_rescan(gallery_id, 2)

    gallery = await _gallery(db_session_factory, gallery_id)
    assert (gallery.pages, gallery.download_status) == (0, "complete")
    assert await _rows(db_session_factory, gallery_id) == [2]
