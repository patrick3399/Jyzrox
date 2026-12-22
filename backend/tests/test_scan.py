"""
Tests for worker/scan.py — rescan_library_job, rescan_gallery_job,
auto_discover_job, scheduled_scan_job, and rescan_by_path_job.

Strategy: Mock-DB pattern (patch the AsyncSessionLocal global of each scan_* module).
Redis is provided via ctx["redis"] as an AsyncMock.
Filesystem operations are mocked via patch on resolve_blob_path / thumb_dir.
"""

from pathlib import Path
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _mock_shared_thumbnail_cleanup():
    """Mock-DB scan tests do not model the lifecycle service's extra query."""
    with (
        patch(
            "worker.scan_rescan_library.cleanup_unreferenced_thumbnails",
            new_callable=AsyncMock,
            return_value=set(),
        ),
        patch(
            "worker.scan_rescan_gallery.cleanup_unreferenced_thumbnails",
            new_callable=AsyncMock,
            return_value=set(),
        ),
    ):
        yield


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _make_redis() -> AsyncMock:
    """Return a fully-wired mock Redis compatible with worker.scan_* usage."""
    r = AsyncMock()
    r.get = AsyncMock(return_value=None)
    r.set = AsyncMock(return_value=True)
    r.setex = AsyncMock(return_value=True)
    r.delete = AsyncMock(return_value=1)
    return r


def _make_blob(sha: str = "abc123", ext: str = ".jpg", storage: str = "cas") -> MagicMock:
    blob = MagicMock()
    blob.sha256 = sha
    blob.extension = ext
    blob.storage = storage
    blob.external_path = None
    return blob


def _make_image(
    image_id: int = 1,
    gallery_id: int = 10,
    page_num: int = 1,
    blob: MagicMock | None = None,
) -> MagicMock:
    img = MagicMock()
    img.id = image_id
    img.gallery_id = gallery_id
    img.page_num = page_num
    img.filename = f"page_{page_num:03d}.jpg"
    img.blob_sha256 = blob.sha256 if blob else None
    img.blob = blob
    img.visibility = "active"
    return img


def _make_gallery(
    gallery_id: int = 10,
    source: str = "ehentai",
    source_id: str = "123",
    download_status: str = "complete",
    import_mode: str = "cas",
    pages: int = 5,
    library_path: str | None = None,
    deleted_at=None,
) -> MagicMock:
    g = MagicMock()
    g.id = gallery_id
    g.source = source
    g.source_id = source_id
    g.download_status = download_status
    g.import_mode = import_mode
    g.pages = pages
    g.library_path = library_path
    g.deleted_at = deleted_at
    g.last_scanned_at = None
    g.source_path = None
    return g


def _make_session(
    gallery_ids: list[int] | None = None,
    galleries: list[MagicMock] | None = None,
    images: list[MagicMock] | None = None,
    gallery_get_result: MagicMock | None = None,
) -> MagicMock:
    """
    Build a mock async SQLAlchemy session that can be used as an async
    context manager and satisfies the execute/scalars/all pattern.
    """
    session = AsyncMock()

    # Support session.get(Gallery, id) for rescan_gallery_job
    session.get = AsyncMock(return_value=gallery_get_result)

    # Build a flexible execute side_effect sequence.
    # The default returns empty results; callers override as needed.
    _ids_result = MagicMock()
    _ids_result.scalars.return_value.all.return_value = gallery_ids or []

    _imgs_result = MagicMock()
    _imgs_result.scalars.return_value.all.return_value = images or []

    _gals_result = MagicMock()
    _gals_result.scalars.return_value.all.return_value = galleries or []

    # Default: cycle through (ids, images, galleries) — tests can override
    session.execute = AsyncMock(
        side_effect=[_ids_result, _imgs_result, _gals_result] + [_imgs_result] * 10  # enough for repeated calls
    )

    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.delete = AsyncMock()
    session.rollback = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session


# ---------------------------------------------------------------------------
# TestRescanLibraryJob
# ---------------------------------------------------------------------------


class TestLibraryDiscoveryTrashedGuard:
    async def test_conflict_with_trashed_gallery_returns_none_and_keeps_update_guard(self, tmp_path):
        from worker.scan import _discover_single_library_dir, _LibrarySpec

        current = tmp_path / "gallery"
        current.mkdir()
        session = AsyncMock()
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        session.execute.return_value = result

        request = await _discover_single_library_dir(
            session,
            _LibrarySpec(path=str(tmp_path), pattern="{title}", import_mode="copy"),
            current,
        )

        assert request is None
        statement = str(session.execute.await_args.args[0])
        assert "WHERE galleries.deleted_at IS NULL" in statement


class TestLibraryDiscoveryCategory:
    """{category} is derived from the path on insert only (first-import-only)."""

    @pytest.fixture(autouse=True)
    def _registry(self, monkeypatch):
        import worker.scan_common as scan

        async def _resolve(_session, raw):
            from core.local_category_plan import normalize_category

            return normalize_category(raw)  # registry stubbed as "everything registered"

        monkeypatch.setattr(scan, "resolve_category", _resolve)

    @staticmethod
    def _run(tmp_path, pattern, rel_parts):
        from worker.scan import _LibrarySpec

        current = tmp_path.joinpath(*rel_parts)
        current.mkdir(parents=True)
        session = AsyncMock()
        result = MagicMock()
        result.scalar_one_or_none.return_value = 1
        session.execute.return_value = result
        return session, current, _LibrarySpec(path=str(tmp_path), pattern=pattern, import_mode="link")

    async def test_category_group_is_bound_as_insert_parameter(self, tmp_path):
        from worker.scan import _discover_single_library_dir

        session, current, spec = self._run(tmp_path, "{category}/{artist}/{title}", ["Cosplay", "abfluss", "g1"])
        await _discover_single_library_dir(session, spec, current)

        params = session.execute.await_args.args[1]
        assert params["category"] == "Cosplay"
        assert params["artist_id"] == "local:abfluss"

    async def test_category_is_not_in_the_on_conflict_update_list(self, tmp_path):
        """Re-discovery must never overwrite a category the user edited."""
        from worker.scan import _discover_single_library_dir

        session, current, spec = self._run(tmp_path, "{category}/{artist}/{title}", ["Cosplay", "abfluss", "g1"])
        await _discover_single_library_dir(session, spec, current)

        statement = str(session.execute.await_args.args[0])
        update_clause = statement.split("DO UPDATE SET", 1)[1]
        assert "category" not in update_clause
        # the fields that DO follow the path must still be updated
        assert "title = EXCLUDED.title" in update_clause
        assert "artist_id = EXCLUDED.artist_id" in update_clause

    async def test_pattern_without_category_binds_none(self, tmp_path):
        from worker.scan import _discover_single_library_dir

        session, current, spec = self._run(tmp_path, "{artist}/{title}", ["abfluss", "g1"])
        await _discover_single_library_dir(session, spec, current)

        assert session.execute.await_args.args[1]["category"] is None

    async def test_trashed_guard_survives_the_category_column(self, tmp_path):
        """The HR-014 guard must remain on the DO UPDATE branch."""
        from worker.scan import _discover_single_library_dir

        session, current, spec = self._run(tmp_path, "{category}/{artist}/{title}", ["Cosplay", "abfluss", "g1"])
        await _discover_single_library_dir(session, spec, current)

        assert "WHERE galleries.deleted_at IS NULL" in str(session.execute.await_args.args[0])

    async def test_category_folder_name_with_surrounding_whitespace_is_trimmed(self, tmp_path):
        """Discovery must run the matched {category} group through
        normalize_category, which trims whitespace, before binding it."""
        from worker.scan import _discover_single_library_dir

        session, current, spec = self._run(tmp_path, "{category}/{artist}/{title}", ["  Cosplay  ", "abfluss", "g1"])
        await _discover_single_library_dir(session, spec, current)

        assert session.execute.await_args.args[1]["category"] == "Cosplay"

    async def test_category_folder_name_over_64_chars_binds_none_and_still_imports(self, tmp_path):
        """A too-long folder name must not abort discovery: normalize_category
        degrades it to None instead, and the gallery is still enqueued for
        import — a bad category folder name must not block ingest."""
        from worker.scan import _discover_single_library_dir, _ImportRequest

        long_category = "x" * 65
        session, current, spec = self._run(tmp_path, "{category}/{artist}/{title}", [long_category, "abfluss", "g1"])
        result = await _discover_single_library_dir(session, spec, current)

        assert session.execute.await_args.args[1]["category"] is None
        assert isinstance(result, _ImportRequest)

    async def test_category_still_excluded_from_do_update_set_after_normalization(self, tmp_path):
        """Reinforces test_category_is_not_in_the_on_conflict_update_list: the
        switch to normalize_category must not accidentally reintroduce
        `category` into the DO UPDATE SET clause."""
        from worker.scan import _discover_single_library_dir

        session, current, spec = self._run(tmp_path, "{category}/{artist}/{title}", ["Cosplay", "abfluss", "g1"])
        await _discover_single_library_dir(session, spec, current)

        statement = str(session.execute.await_args.args[0])
        update_clause = statement.split("DO UPDATE SET", 1)[1]
        assert "category" not in update_clause


class TestRescanLibraryJob:
    """Tests for rescan_library_job(ctx)."""

    async def test_empty_library_returns_total_zero(self):
        """Empty DB (no galleries) should return total=0 without errors."""
        from worker.scan import rescan_library_job

        session = _make_session(gallery_ids=[], galleries=[], images=[])
        r = _make_redis()

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("core.watcher.watcher_instance", None),
        ):
            result = await rescan_library_job({"redis": r})

        assert result["total"] == 0
        assert result["status"] == "done"

    async def test_rescan_yields_to_the_event_loop_between_galleries(self):
        """The per-gallery checks are synchronous filesystem calls; each gallery must yield once."""
        from worker.scan import rescan_library_job

        galleries = [_make_gallery(gallery_id=gid, pages=0) for gid in (10, 11, 12)]
        session = _make_session(gallery_ids=[10, 11, 12], galleries=galleries, images=[])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("core.watcher.watcher_instance", None),
            patch("worker.scan_rescan_library.asyncio.sleep", new_callable=AsyncMock) as sleep,
        ):
            result = await rescan_library_job({"redis": _make_redis()})

        assert result["total"] == 3
        assert [call.args for call in sleep.await_args_list] == [(0,), (0,), (0,)]

    async def test_missing_blob_files_removes_image_records(self):
        """Images whose blob files are missing on disk should be deleted."""
        from worker.scan import rescan_library_job

        blob = _make_blob(sha="deadbeef")
        img = _make_image(image_id=1, gallery_id=10, blob=blob)
        gallery = _make_gallery(gallery_id=10, pages=1)

        # ids result → images result → galleries result
        session = AsyncMock()
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.delete = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        ids_res = MagicMock()
        ids_res.scalars.return_value.all.return_value = [10]

        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = [img]

        gals_res = MagicMock()
        gals_res.scalars.return_value.all.return_value = [gallery]

        session.execute = AsyncMock(side_effect=[ids_res, imgs_res, gals_res, MagicMock(), MagicMock()])

        r = _make_redis()

        missing_path = MagicMock(spec=Path)
        missing_path.exists.return_value = False

        thumb_path = MagicMock(spec=Path)
        thumb_path.exists.return_value = False
        thumb_path.__truediv__ = lambda self, other: MagicMock(exists=MagicMock(return_value=False))

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.thumb_dir", return_value=thumb_path),
            patch("core.watcher.watcher_instance", None),
        ):
            result = await rescan_library_job({"redis": r})

        assert result["status"] == "done"
        # Confirm at least one execute call used a DELETE statement (batch image removal).
        # The batch delete is issued via sqlalchemy text(); check via the raw SQL string.
        all_executed = session.execute.call_args_list
        delete_calls = [c for c in all_executed if c.args and "DELETE" in str(c.args[0]).upper()]
        assert delete_calls, "Expected a batch DELETE execute call for missing images"

    async def test_missing_file_decrements_blob_refs_before_gallery_rows_are_flushed(self):
        """Lock order must be blobs → galleries, the same as the importer.

        The loop leaves gallery updates (pages, last_scanned_at) pending. If the
        ref_count UPDATE autoflushes them first, this job locks gallery rows
        before blob rows. An import that holds a blob lock and then updates its
        own gallery row deadlocks with that (prod, 2026-10-07 23:24:47:
        "UPDATE blobs SET ref_count" vs "UPDATE galleries SET pages").
        """
        from worker.scan import rescan_library_job

        blob = _make_blob(sha="deadbeef")
        img = _make_image(image_id=1, gallery_id=10, blob=blob)
        gallery = _make_gallery(gallery_id=10, pages=1)
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        autoflush_suspended = {"now": False}

        class _NoAutoflush:
            def __enter__(self):
                autoflush_suspended["now"] = True

            def __exit__(self, *exc):
                autoflush_suspended["now"] = False
                return False

        session.no_autoflush = _NoAutoflush()
        suspended_during_decrement: list[bool] = []

        async def record_decrement(*_args, **_kwargs):
            suspended_during_decrement.append(autoflush_suspended["now"])

        missing_path = MagicMock(spec=Path)
        missing_path.exists.return_value = False

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_rescan_library.decrement_ref_count", side_effect=record_decrement),
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
        ):
            result = await rescan_library_job({"redis": _make_redis()})

        assert result["status"] == "done"
        assert suspended_during_decrement == [True], (
            "blob ref_count updates must run with autoflush suspended so pending "
            "gallery updates are not sent (and gallery rows locked) first"
        )

    async def test_vanished_link_gallery_update_is_flushed_before_its_row_is_deleted(self):
        """Pending gallery updates must be flushed before the raw DELETEs.

        The raw `DELETE FROM galleries` is invisible to the ORM and textual
        statements do not autoflush. With autoflush suspended around the
        ref_count updates, `gallery.pages = 0` stayed pending until commit and
        the UPDATE then matched no row (prod, 2026-10-07 23:42:52:
        "UPDATE statement on table 'galleries' expected to update 1 row(s); 0
        were matched"). The flush must also come after the blob updates so the
        lock order stays blobs → galleries.
        """
        from worker.scan import rescan_library_job

        blob = _make_blob(sha="deadbeef", storage="external")
        img = _make_image(image_id=1, gallery_id=10, blob=blob)
        img.external_path = "/mnt/lib/gone/001.jpg"
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="link", pages=1)

        order: list[str] = []
        ids_res = MagicMock()
        ids_res.scalars.return_value.all.return_value = [10]
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = [img]
        gals_res = MagicMock()
        gals_res.scalars.return_value.all.return_value = [gallery]
        scripted = [ids_res, imgs_res, gals_res]

        async def execute(statement, *_args, **_kwargs):
            sql = " ".join(str(statement).split()).upper()
            if sql.startswith("DELETE FROM"):
                order.append(" ".join(sql.split()[:3]))
            return scripted.pop(0) if scripted else MagicMock()

        async def flush():
            order.append("FLUSH")

        async def decrement(*_args, **_kwargs):
            order.append("DECREMENT")

        session = AsyncMock()
        session.execute = AsyncMock(side_effect=execute)
        session.flush = AsyncMock(side_effect=flush)
        session.commit = AsyncMock()
        session.no_autoflush = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        missing_path = MagicMock(spec=Path)
        missing_path.exists.return_value = False

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_rescan_library.decrement_ref_count", side_effect=decrement),
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
        ):
            result = await rescan_library_job({"redis": _make_redis()})

        assert result["status"] == "done"
        assert order == ["DECREMENT", "FLUSH", "DELETE FROM IMAGES", "DELETE FROM GALLERIES"]

    async def test_gallery_with_zero_pages_marked_missing(self):
        """Gallery with 0 remaining pages (non-link mode) → download_status='missing'."""
        from worker.scan import rescan_library_job

        blob = _make_blob(sha="sha_zero")
        img = _make_image(image_id=2, gallery_id=20, blob=blob)
        gallery = _make_gallery(gallery_id=20, pages=1, import_mode="cas")

        session = AsyncMock()
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.delete = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        ids_res = MagicMock()
        ids_res.scalars.return_value.all.return_value = [20]
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = [img]
        gals_res = MagicMock()
        gals_res.scalars.return_value.all.return_value = [gallery]

        session.execute = AsyncMock(side_effect=[ids_res, imgs_res, gals_res, MagicMock(), MagicMock()])

        r = _make_redis()
        missing_path = MagicMock(spec=Path)
        missing_path.exists.return_value = False
        thumb_path = MagicMock(spec=Path)
        thumb_path.exists.return_value = False
        thumb_path.__truediv__ = lambda self, other: MagicMock(exists=MagicMock(return_value=False))

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.thumb_dir", return_value=thumb_path),
            patch("core.watcher.watcher_instance", None),
        ):
            await rescan_library_job({"redis": r})

        assert gallery.download_status == "missing"

    async def test_cancel_signal_respected(self):
        """Cancel signal (b'cancel' in Redis) should stop processing and return 'cancelled'."""
        from worker.scan import rescan_library_job

        session = AsyncMock()
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        ids_res = MagicMock()
        ids_res.scalars.return_value.all.return_value = [30]
        session.execute = AsyncMock(return_value=ids_res)

        r = _make_redis()
        # Simulate cancel flag already set before first chunk
        r.get = AsyncMock(return_value=b"cancel")

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("core.watcher.watcher_instance", None),
        ):
            result = await rescan_library_job({"redis": r})

        assert result["status"] == "cancelled"
        r.delete.assert_awaited_with("rescan:cancel")
        # Progress key should be set with cancelled status
        setex_calls = [str(c) for c in r.setex.call_args_list]
        assert any("cancelled" in c for c in setex_calls)

    async def test_progress_written_to_redis(self):
        """Progress should be written to 'rescan:progress' key during scan."""
        from worker.scan import rescan_library_job

        session = _make_session(gallery_ids=[], galleries=[], images=[])
        r = _make_redis()

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("core.watcher.watcher_instance", None),
        ):
            await rescan_library_job({"redis": r})

        # setex called for progress key (even with 0 galleries — done status)
        r.setex.assert_awaited()
        key_args = [c.args[0] for c in r.setex.call_args_list]
        assert "rescan:progress" in key_args

    async def test_thumbnails_enqueued_for_images_missing_thumbs(self):
        """Galleries with images lacking thumb_160.webp should enqueue thumbnail_job."""
        from worker.scan import rescan_library_job

        blob = _make_blob(sha="thumbsha")
        img = _make_image(image_id=3, gallery_id=40, blob=blob)
        gallery = _make_gallery(gallery_id=40, pages=1)

        session = AsyncMock()
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        ids_res = MagicMock()
        ids_res.scalars.return_value.all.return_value = [40]
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = [img]
        gals_res = MagicMock()
        gals_res.scalars.return_value.all.return_value = [gallery]

        session.execute = AsyncMock(side_effect=[ids_res, imgs_res, gals_res])

        r = _make_redis()

        # File exists — so image is not removed
        existing_path = MagicMock(spec=Path)
        existing_path.exists.return_value = True

        # Thumb dir exists but thumb_160.webp does NOT → missing_thumb = True
        thumb_160 = MagicMock(spec=Path)
        thumb_160.exists.return_value = False
        thumb_path = MagicMock(spec=Path)
        thumb_path.__truediv__ = lambda self, other: thumb_160

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.thumb_dir", return_value=thumb_path),
            patch("worker.scan_common.thumbnails_complete_at", return_value=False),
            patch("core.watcher.watcher_instance", None),
            patch("core.queue.enqueue", new_callable=AsyncMock) as mock_enqueue,
        ):
            await rescan_library_job({"redis": r})

        assert [c.args[0] for c in mock_enqueue.call_args_list] == [
            "cover_thumbnail_job",
            "thumbnail_job",
        ]
        mock_enqueue.assert_any_call(
            "cover_thumbnail_job",
            gallery_id=40,
            _timeout=300,
            _job_id="cover-thumbnail:40",
        )
        mock_enqueue.assert_any_call(
            "thumbnail_job",
            gallery_id=40,
            _timeout=3600,
            _job_id="thumbnail:40",
        )

    async def test_watcher_paused_and_resumed(self):
        """Watcher should be paused at the start and resumed at the end."""
        from worker.scan import rescan_library_job

        session = _make_session(gallery_ids=[], galleries=[], images=[])
        r = _make_redis()

        mock_watcher = MagicMock()
        mock_watcher.is_running = True
        mock_watcher.pause = MagicMock()
        mock_watcher.resume = MagicMock()

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("core.watcher.watcher_instance", mock_watcher),
            # The job imports watcher_instance inside the function body
            patch("worker.scan_rescan_library.__builtins__", __builtins__),
        ):
            # Patch the import inside the function
            import core.watcher as _cw

            original = _cw.watcher_instance
            _cw.watcher_instance = mock_watcher
            try:
                await rescan_library_job({"redis": r})
            finally:
                _cw.watcher_instance = original

        mock_watcher.pause.assert_called_once()
        mock_watcher.resume.assert_called_once()

    async def test_no_thumbnail_enqueue_when_thumbs_present(self):
        """No thumbnail_job should be enqueued when all thumbnails already exist."""
        from worker.scan import rescan_library_job

        blob = _make_blob(sha="hasthumb")
        img = _make_image(image_id=5, gallery_id=50, blob=blob)
        gallery = _make_gallery(gallery_id=50, pages=1)

        session = AsyncMock()
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        ids_res = MagicMock()
        ids_res.scalars.return_value.all.return_value = [50]
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = [img]
        gals_res = MagicMock()
        gals_res.scalars.return_value.all.return_value = [gallery]

        session.execute = AsyncMock(side_effect=[ids_res, imgs_res, gals_res])

        r = _make_redis()

        existing_path = MagicMock(spec=Path)
        existing_path.exists.return_value = True

        thumb_160 = MagicMock(spec=Path)
        thumb_160.exists.return_value = True  # thumb IS present
        thumb_path = MagicMock(spec=Path)
        thumb_path.__truediv__ = lambda self, other: thumb_160

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.thumb_dir", return_value=thumb_path),
            patch("worker.scan_common.thumbnails_complete_at", return_value=True),
            patch("core.watcher.watcher_instance", None),
            patch("core.queue.enqueue", new_callable=AsyncMock) as mock_enqueue,
        ):
            await rescan_library_job({"redis": r})

        mock_enqueue.assert_not_awaited()

    async def test_page_and_thumbnail_stats_run_off_the_event_loop(self):
        """Per-image exists() calls stalled every job sharing the worker; they must run in a thread."""
        import threading

        from worker.scan import rescan_library_job

        blob = _make_blob(sha="offloop")
        img = _make_image(image_id=6, gallery_id=60, blob=blob)
        gallery = _make_gallery(gallery_id=60, pages=1)
        session = _make_session(gallery_ids=[60], galleries=[gallery], images=[img])

        stat_threads: list[int] = []

        def _exists():
            stat_threads.append(threading.get_ident())
            return True

        def _thumbs_complete(_dir):
            stat_threads.append(threading.get_ident())
            return True

        existing_path = MagicMock(spec=Path)
        existing_path.exists.side_effect = _exists

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.thumbnails_complete_at", side_effect=_thumbs_complete),
            patch("core.watcher.watcher_instance", None),
            patch("core.queue.enqueue", new_callable=AsyncMock),
        ):
            await rescan_library_job({"redis": _make_redis()})

        assert len(stat_threads) == 2
        assert threading.get_ident() not in stat_threads

    async def test_missing_library_root_does_not_remove_link_gallery_images(self, tmp_path):
        """An unmounted root makes every link file look deleted; nothing may be removed."""
        from worker.scan import rescan_library_job

        blob = _make_blob(sha="deadbeef", storage="external")
        img = _make_image(image_id=1, gallery_id=10, blob=blob)
        img.external_path = str(tmp_path / "unmounted" / "g" / "001.jpg")
        gallery = _make_gallery(
            gallery_id=10, source="local", import_mode="link", pages=1, library_path=str(tmp_path / "unmounted")
        )
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
        ):
            result = await rescan_library_job({"redis": _make_redis()})

        assert result["status"] == "done"
        decrement.assert_not_awaited()
        statements = [str(call.args[0]).upper() for call in session.execute.call_args_list if call.args]
        assert not any(statement.lstrip().startswith("DELETE") for statement in statements), statements
        assert gallery.pages == 1

    async def test_vanished_link_source_holds_gallery_instead_of_deleting_it(self, tmp_path):
        """A folder renamed while nobody watched looks deleted; identity must survive it."""
        from worker.scan import rescan_library_job

        root = tmp_path / "root"
        root.mkdir()
        (root / "other").mkdir()
        blob = _make_blob(sha="deadbeef", storage="external")
        img = _make_image(image_id=1, gallery_id=10, blob=blob)
        img.external_path = str(root / "renamed-away" / "001.jpg")
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="link", pages=1, library_path=str(root))
        gallery.source_path = str(root / "renamed-away")
        gallery.source_dir_mtime_ns = 123
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
            patch("worker.scan_vanished.invalidate_sources_cache", new_callable=AsyncMock),
        ):
            result = await rescan_library_job({"redis": _make_redis()})

        assert result["status"] == "done"
        decrement.assert_not_awaited()
        statements = [str(call.args[0]).upper() for call in session.execute.call_args_list if call.args]
        assert not any(statement.lstrip().startswith("DELETE") for statement in statements), statements
        assert gallery.pages == 1
        assert gallery.download_status == "missing"
        assert gallery.deleted_at is None
        assert gallery.last_scanned_at is not None
        # Armed mtime would skip the diff that restores the gallery when the folder returns.
        assert gallery.source_dir_mtime_ns is None

    async def test_vanished_link_source_within_grace_stays_held(self, tmp_path):
        from datetime import UTC, datetime, timedelta

        from worker.scan import VANISHED_LINK_GALLERY_GRACE, rescan_library_job

        root = tmp_path / "root"
        root.mkdir()
        (root / "other").mkdir()
        img = _make_image(image_id=1, gallery_id=10, blob=_make_blob(sha="deadbeef", storage="external"))
        img.external_path = str(root / "gone" / "001.jpg")
        gallery = _make_gallery(
            gallery_id=10,
            source="local",
            import_mode="link",
            pages=1,
            library_path=str(root),
            download_status="missing",
        )
        gallery.source_path = str(root / "gone")
        noticed_at = datetime.now(UTC) - VANISHED_LINK_GALLERY_GRACE + timedelta(hours=1)
        gallery.last_scanned_at = noticed_at
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
            patch("worker.scan_vanished.invalidate_sources_cache", new_callable=AsyncMock),
        ):
            await rescan_library_job({"redis": _make_redis()})

        assert gallery.deleted_at is None
        # The clock must not restart on every scan, or the grace period never ends.
        assert gallery.last_scanned_at == noticed_at

    async def test_vanished_link_source_past_grace_moves_gallery_to_trash(self, tmp_path):
        from datetime import UTC, datetime, timedelta

        from worker.scan import VANISHED_LINK_GALLERY_GRACE, rescan_library_job

        root = tmp_path / "root"
        root.mkdir()
        (root / "other").mkdir()
        img = _make_image(image_id=1, gallery_id=10, blob=_make_blob(sha="deadbeef", storage="external"))
        img.external_path = str(root / "gone" / "001.jpg")
        gallery = _make_gallery(
            gallery_id=10,
            source="local",
            import_mode="link",
            pages=1,
            library_path=str(root),
            download_status="missing",
        )
        gallery.source_path = str(root / "gone")
        gallery.last_scanned_at = datetime.now(UTC) - VANISHED_LINK_GALLERY_GRACE - timedelta(hours=1)
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
            patch("worker.scan_vanished.invalidate_sources_cache", new_callable=AsyncMock) as invalidate,
        ):
            await rescan_library_job({"redis": _make_redis()})

        assert gallery.deleted_at is not None
        decrement.assert_not_awaited()
        statements = [str(call.args[0]).upper() for call in session.execute.call_args_list if call.args]
        assert not any(statement.lstrip().startswith("DELETE") for statement in statements), statements
        invalidate.assert_awaited_once()

    async def test_link_gallery_with_live_page_outside_vanished_source_is_not_held(self, tmp_path):
        """A merged gallery still has readable pages elsewhere, so it is not gone."""
        from worker.scan import rescan_library_job

        root = tmp_path / "root"
        root.mkdir()
        live = root / "other" / "001.jpg"
        live.parent.mkdir()
        live.write_bytes(b"jpeg")
        img = _make_image(image_id=1, gallery_id=10, blob=_make_blob(sha="deadbeef", storage="external"))
        img.external_path = str(live)
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="link", pages=1, library_path=str(root))
        gallery.source_path = str(root / "gone")
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library._has_thumb_160", return_value=True),
            patch("worker.scan_common._has_thumb_160", return_value=True),
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
        ):
            await rescan_library_job({"redis": _make_redis()})

        assert gallery.download_status == "complete"


# ---------------------------------------------------------------------------
# TestRescanGalleryJob
# ---------------------------------------------------------------------------


class TestRescanGalleryJob:
    """Tests for rescan_gallery_job(ctx, gallery_id)."""

    async def test_gallery_not_found_returns_failed(self):
        """gallery_id that does not exist should return status='failed'."""
        from worker.scan import rescan_gallery_job

        session = AsyncMock()
        session.get = AsyncMock(return_value=None)
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        r = _make_redis()

        with patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session):
            result = await rescan_gallery_job({"redis": r}, gallery_id=999)

        assert result["status"] == "failed"
        assert "not found" in result["error"]

    async def test_trashed_gallery_is_not_mutated_by_rescan(self):
        """Edge case #58: a soft-deleted (trashed) gallery must be skipped by
        rescan so its images/pages/thumbnails are not mutated before trash
        retention expires. Only trash GC may mutate trashed galleries.

        Without the guard, the watcher-triggered rescan_by_path_job path
        (filesystem edits inside a still-present source dir) would delete the
        missing-blob image and renumber pages on a trashed gallery.
        """
        from datetime import UTC, datetime

        from worker.scan import rescan_gallery_job

        gallery = _make_gallery(gallery_id=100, pages=1, deleted_at=datetime.now(UTC))

        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.delete = AsyncMock()
        session.execute = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        r = _make_redis()

        with patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session):
            result = await rescan_gallery_job({"redis": r}, gallery_id=100)

        # session.execute must never run: we never reached the image query.
        session.execute.assert_not_called()

        # The trashed gallery must be left untouched: no image deletion,
        # no commit, and the rescan reports it was skipped.
        assert result["status"] == "skipped"
        session.delete.assert_not_called()
        session.commit.assert_not_called()

    async def test_missing_images_removed_from_db(self):
        """Images whose blob files are missing should be deleted from the session."""
        from worker.scan import rescan_gallery_job

        blob = _make_blob(sha="missingsha")
        img = _make_image(image_id=10, gallery_id=100, blob=blob)
        gallery = _make_gallery(gallery_id=100, pages=1)

        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.delete = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        # execute returns: excluded_blobs, images (step1), surviving_images, final_images
        excl_res = MagicMock()
        excl_res.scalars.return_value.all.return_value = []
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = [img]
        surv_res = MagicMock()
        surv_res.scalars.return_value.all.return_value = []
        final_res = MagicMock()
        final_res.scalars.return_value.all.return_value = []

        session.execute = AsyncMock(side_effect=[excl_res, imgs_res, surv_res, final_res])

        r = _make_redis()

        missing_path = MagicMock(spec=Path)
        missing_path.exists.return_value = False
        thumb_path = MagicMock(spec=Path)
        thumb_path.exists.return_value = False
        thumb_path.__truediv__ = lambda self, other: MagicMock(exists=MagicMock(return_value=False))

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.thumb_dir", return_value=thumb_path),
            patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock),
            patch(
                "worker.scan_rescan_gallery.library_dir", return_value=MagicMock(exists=MagicMock(return_value=False))
            ),
        ):
            result = await rescan_gallery_job({"redis": r}, gallery_id=100)

        session.delete.assert_awaited_with(img)
        assert result["removed"] == 1

    async def test_new_files_discovered_and_added(self):
        """New image files on disk should be added to the DB."""
        from worker.scan import rescan_gallery_job

        gallery = _make_gallery(gallery_id=200, pages=0, download_status="missing")

        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.delete = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        excl_res = MagicMock()
        excl_res.scalars.return_value.all.return_value = []
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = []  # no existing images
        surv_res = MagicMock()
        surv_res.scalars.return_value.all.return_value = []
        final_res = MagicMock()
        # final count after insert
        final_img = _make_image(image_id=20, gallery_id=200)
        final_res.scalars.return_value.all.return_value = [final_img]

        # pg_insert result (on_conflict_do_nothing) — scalar_one_or_none returns
        # a row, triggering an UPDATE for the blob's ref_count
        insert_exec_res = MagicMock()
        update_ref_res = MagicMock()

        session.execute = AsyncMock(
            side_effect=[excl_res, imgs_res, surv_res, insert_exec_res, update_ref_res, final_res]
        )

        r = _make_redis()

        # Create a real temp file to iterate over
        import pathlib
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            new_file = pathlib.Path(tmpdir) / "001.jpg"
            new_file.write_bytes(b"fake_image_data")

            fake_gallery_dir = MagicMock(spec=Path)
            fake_gallery_dir.exists.return_value = True
            fake_gallery_dir.is_dir.return_value = True
            fake_gallery_dir.iterdir.return_value = [new_file]

            mock_blob = _make_blob(sha="newfilesha")

            with (
                patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
                patch("worker.scan_rescan_gallery.library_dir", return_value=fake_gallery_dir),
                patch("worker.scan_rescan_gallery._sha256", return_value="newfilesha"),
                patch("worker.scan_rescan_gallery.store_blob", new_callable=AsyncMock, return_value=mock_blob),
                patch("worker.scan_rescan_gallery.create_library_symlink", new_callable=AsyncMock),
                patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock),
            ):
                result = await rescan_gallery_job({"redis": r}, gallery_id=200)

        assert result["added"] == 1
        assert result["status"] == "done"

    async def test_excluded_blobs_skipped(self):
        """Files whose sha256 is in the excluded_blobs set should be skipped."""
        from worker.scan import rescan_gallery_job

        gallery = _make_gallery(gallery_id=300, pages=0)

        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        excl_res = MagicMock()
        excl_res.scalars.return_value.all.return_value = ["excludedsha"]
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = []
        surv_res = MagicMock()
        surv_res.scalars.return_value.all.return_value = []
        final_res = MagicMock()
        final_res.scalars.return_value.all.return_value = []

        session.execute = AsyncMock(side_effect=[excl_res, imgs_res, surv_res, final_res])

        r = _make_redis()

        import pathlib
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            excl_file = pathlib.Path(tmpdir) / "excluded.jpg"
            excl_file.write_bytes(b"data")

            fake_gallery_dir = MagicMock(spec=Path)
            fake_gallery_dir.exists.return_value = True
            fake_gallery_dir.is_dir.return_value = True
            fake_gallery_dir.iterdir.return_value = [excl_file]

            store_blob_mock = AsyncMock()

            with (
                patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
                patch("worker.scan_rescan_gallery.library_dir", return_value=fake_gallery_dir),
                patch("worker.scan_rescan_gallery._sha256", return_value="excludedsha"),
                patch("worker.scan_rescan_gallery.store_blob", store_blob_mock),
                patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock),
            ):
                result = await rescan_gallery_job({"redis": r}, gallery_id=300)

        # store_blob should NOT have been called since the file is excluded
        store_blob_mock.assert_not_awaited()
        assert result["added"] == 0

    async def test_status_transitions_missing_to_complete_when_files_found(self):
        """Gallery with download_status='missing' should become 'complete' when files are found."""
        from worker.scan import rescan_gallery_job

        gallery = _make_gallery(gallery_id=400, pages=0, download_status="missing")

        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        blob = _make_blob(sha="foundsha")
        existing_img = _make_image(image_id=30, gallery_id=400, blob=blob)

        excl_res = MagicMock()
        excl_res.scalars.return_value.all.return_value = []
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = [existing_img]
        surv_res = MagicMock()
        surv_res.scalars.return_value.all.return_value = [existing_img]
        final_res = MagicMock()
        final_res.scalars.return_value.all.return_value = [existing_img]

        session.execute = AsyncMock(side_effect=[excl_res, imgs_res, surv_res, final_res])

        r = _make_redis()

        existing_path = MagicMock(spec=Path)
        existing_path.exists.return_value = True
        thumb_160 = MagicMock(spec=Path)
        thumb_160.exists.return_value = True
        thumb_path = MagicMock(spec=Path)
        thumb_path.__truediv__ = lambda self, other: thumb_160

        fake_gallery_dir = MagicMock(spec=Path)
        fake_gallery_dir.exists.return_value = True
        fake_gallery_dir.is_dir.return_value = True
        fake_gallery_dir.iterdir.return_value = []  # no new files on disk

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.thumb_dir", return_value=thumb_path),
            patch("worker.scan_rescan_gallery.library_dir", return_value=fake_gallery_dir),
            patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock),
        ):
            result = await rescan_gallery_job({"redis": r}, gallery_id=400)

        assert gallery.download_status == "complete"
        assert result["status"] == "done"
        assert result["pages"] == 1

    async def test_page_and_thumbnail_stats_run_off_the_event_loop(self):
        """Per-image exists() calls stalled every job sharing the worker; they must run in a thread."""
        import threading

        from worker.scan import rescan_gallery_job

        gallery = _make_gallery(gallery_id=410, pages=1, download_status="complete")
        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        img = _make_image(image_id=31, gallery_id=410, blob=_make_blob(sha="offloop2"))
        results = []
        for rows in ([], [img], [img], [img]):
            res = MagicMock()
            res.scalars.return_value.all.return_value = rows
            results.append(res)
        session.execute = AsyncMock(side_effect=results)

        stat_threads: list[int] = []

        def _exists():
            stat_threads.append(threading.get_ident())
            return True

        def _thumbs_complete(_dir):
            stat_threads.append(threading.get_ident())
            return True

        existing_path = MagicMock(spec=Path)
        existing_path.exists.side_effect = _exists
        fake_gallery_dir = MagicMock(spec=Path)
        fake_gallery_dir.exists.return_value = True
        fake_gallery_dir.is_dir.return_value = True
        fake_gallery_dir.iterdir.return_value = []

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=existing_path),
            patch("worker.scan_common.thumbnails_complete_at", side_effect=_thumbs_complete),
            patch("worker.scan_rescan_gallery.library_dir", return_value=fake_gallery_dir),
            patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock),
        ):
            result = await rescan_gallery_job({"redis": _make_redis()}, gallery_id=410)

        assert result["status"] == "done"
        assert len(stat_threads) >= 2
        assert threading.get_ident() not in stat_threads[:2]

    async def test_zero_pages_non_link_mode_marks_missing(self):
        """Gallery with 0 pages and import_mode != 'link' should be marked 'missing'."""
        from worker.scan import rescan_gallery_job

        gallery = _make_gallery(gallery_id=500, pages=1, download_status="complete", import_mode="cas")

        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.delete = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        blob = _make_blob(sha="lostsha")
        img = _make_image(image_id=40, gallery_id=500, blob=blob)

        excl_res = MagicMock()
        excl_res.scalars.return_value.all.return_value = []
        imgs_res = MagicMock()
        imgs_res.scalars.return_value.all.return_value = [img]
        surv_res = MagicMock()
        surv_res.scalars.return_value.all.return_value = []
        final_res = MagicMock()
        final_res.scalars.return_value.all.return_value = []

        session.execute = AsyncMock(side_effect=[excl_res, imgs_res, surv_res, final_res])

        r = _make_redis()

        missing_path = MagicMock(spec=Path)
        missing_path.exists.return_value = False
        thumb_path = MagicMock(spec=Path)
        thumb_path.exists.return_value = False
        thumb_path.__truediv__ = lambda self, other: MagicMock(exists=MagicMock(return_value=False))

        fake_gallery_dir = MagicMock(spec=Path)
        fake_gallery_dir.exists.return_value = False

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.resolve_blob_path", return_value=missing_path),
            patch("worker.scan_common.thumb_dir", return_value=thumb_path),
            patch("worker.scan_rescan_gallery.library_dir", return_value=fake_gallery_dir),
            patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock),
        ):
            await rescan_gallery_job({"redis": r}, gallery_id=500)

        assert gallery.download_status == "missing"

    async def test_link_gallery_with_live_source_dir_delegates_to_link_sync(self, tmp_path):
        """A link gallery must use the fingerprint sync instead of re-hashing its folder."""
        from services.link_sync import LinkSyncResult
        from worker.scan import rescan_gallery_job

        source_dir = tmp_path / "g"
        source_dir.mkdir()
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="link", library_path=str(tmp_path))
        gallery.source_path = str(source_dir)
        session = _make_session(gallery_get_result=gallery)
        sync = AsyncMock(return_value=LinkSyncResult(status="synced", added=2, removed=1, pages=5))

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.sync_link_gallery", sync, create=True),
        ):
            result = await rescan_gallery_job({"redis": _make_redis()}, 10)

        sync.assert_awaited_once_with(10, redis=ANY, force=True)
        assert result == {"status": "done", "gallery_id": 10, "removed": 1, "added": 2, "pages": 5}
        session.execute.assert_not_awaited()


# ---------------------------------------------------------------------------
# TestAutoDiscoverJob
# ---------------------------------------------------------------------------


class TestAutoDiscoverJob:
    """Tests for auto_discover_job(ctx)."""

    async def test_queued_watcher_job_skips_after_monitor_disabled(self):
        """Disabling monitoring must stop an already queued watcher discovery job."""
        from worker.scan import auto_discover_job

        redis = AsyncMock()
        redis.get = AsyncMock(return_value=b"0")

        with patch("worker.scan_discover.AsyncSessionLocal") as session_factory:
            result = await auto_discover_job({"redis": redis}, watcher_origin=True)

        assert result == {"status": "skipped", "reason": "watcher_disabled", "discovered": 0}
        session_factory.assert_not_called()

    async def test_empty_library_paths_returns_zero_discovered(self):
        """No library paths configured → discovered=0 without errors."""
        from worker.scan import auto_discover_job

        session = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        existing_res = MagicMock()
        existing_res.all.return_value = []
        session.execute = AsyncMock(return_value=existing_res)

        r = _make_redis()

        with (
            patch("worker.scan_common.get_all_library_paths", new_callable=AsyncMock, return_value=[]),
            patch("worker.scan_discover.AsyncSessionLocal", return_value=session),
        ):
            result = await auto_discover_job({"redis": r})

        assert result["discovered"] == 0

    async def test_hidden_directories_skipped(self):
        """Directories beginning with '.' should not produce gallery candidates."""
        from worker.scan import auto_discover_job

        session = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        existing_res = MagicMock()
        existing_res.all.return_value = []
        session.execute = AsyncMock(return_value=existing_res)

        r = _make_redis()

        import pathlib
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            hidden_dir = pathlib.Path(tmpdir) / ".hidden_gallery"
            hidden_dir.mkdir()
            (hidden_dir / "image.jpg").write_bytes(b"data")

            with (
                patch("worker.scan_common.get_all_library_paths", new_callable=AsyncMock, return_value=[tmpdir]),
                patch("worker.scan_discover.AsyncSessionLocal", return_value=session),
            ):
                result = await auto_discover_job({"redis": r})

        assert result["discovered"] == 0

    async def test_existing_galleries_not_recreated(self, tmp_path):
        """Existing gallery directories must not enqueue replay imports."""
        from worker.scan import _ImportRequest, _LibrarySpec, auto_discover_job

        gallery_dir = tmp_path / "my_gallery"
        gallery_dir.mkdir()
        (gallery_dir / "image.jpg").write_bytes(b"data")

        session = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        existing_res = MagicMock()
        existing_res.scalar_one_or_none.return_value = 42
        session.execute = AsyncMock(return_value=existing_res)

        r = _make_redis()
        request = _ImportRequest(gallery_id=42, source_dir=str(gallery_dir), mode="link")
        with (
            patch(
                "worker.scan_discover._get_library_specs",
                new_callable=AsyncMock,
                return_value=[_LibrarySpec(path=str(tmp_path), pattern="{title}", import_mode="link")],
            ),
            patch("worker.scan_discover._discover_single_library_dir", new_callable=AsyncMock, return_value=request),
            patch("worker.scan_discover.AsyncSessionLocal", return_value=session),
            patch("core.queue.enqueue", new_callable=AsyncMock) as mock_enqueue,
        ):
            result = await auto_discover_job({"redis": r})

        assert result["discovered"] == 0
        mock_enqueue.assert_not_awaited()

    async def test_new_gallery_directories_discovered_and_created(self):
        """New directory with media files should trigger INSERT and enqueue_job."""
        from worker.scan import auto_discover_job

        session = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        r = _make_redis()

        import pathlib
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            gallery_dir = pathlib.Path(tmpdir) / "new_gallery"
            gallery_dir.mkdir()
            (gallery_dir / "image.jpg").write_bytes(b"data")

            # _get_library_specs: SELECT FROM library_paths
            library_paths_res = MagicMock()
            library_paths_res.scalars.return_value.all.return_value = []
            # SELECT Gallery.id: check if gallery already exists
            existing_res = MagicMock()
            existing_res.scalar_one_or_none.return_value = None
            # INSERT RETURNING id result
            insert_res = MagicMock()
            insert_res.scalar_one_or_none.return_value = 99

            # _vanished_link_source_paths: no link gallery has lost its folder
            vanished_res = MagicMock()
            vanished_res.all.return_value = []
            session.execute = AsyncMock(side_effect=[library_paths_res, existing_res, vanished_res, insert_res])

            with (
                patch("worker.scan_common.get_all_library_paths", new_callable=AsyncMock, return_value=[tmpdir]),
                patch("worker.scan_discover.AsyncSessionLocal", return_value=session),
                patch("core.queue.enqueue", new_callable=AsyncMock) as mock_enqueue,
            ):
                result = await auto_discover_job({"redis": r})

        assert result["discovered"] == 1
        mock_enqueue.assert_awaited_once()
        assert mock_enqueue.call_args.args[0] == "local_import_job"

    async def test_only_directories_with_supported_extensions_counted(self):
        """Directory containing only unsupported file types should not create a gallery."""
        from worker.scan import auto_discover_job

        session = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        existing_res = MagicMock()
        existing_res.all.return_value = []
        session.execute = AsyncMock(return_value=existing_res)

        r = _make_redis()

        import pathlib
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            gallery_dir = pathlib.Path(tmpdir) / "text_only"
            gallery_dir.mkdir()
            (gallery_dir / "readme.txt").write_bytes(b"text")
            (gallery_dir / "data.csv").write_bytes(b"csv")

            with (
                patch("worker.scan_common.get_all_library_paths", new_callable=AsyncMock, return_value=[tmpdir]),
                patch("worker.scan_discover.AsyncSessionLocal", return_value=session),
            ):
                result = await auto_discover_job({"redis": r})

        assert result["discovered"] == 0


# ---------------------------------------------------------------------------
# TestScheduledScanJob
# ---------------------------------------------------------------------------


class TestScheduledScanJob:
    """Tests for scheduled_scan_job(ctx)."""

    async def test_cron_not_reached_returns_skipped(self):
        """Should return {'status': 'skipped'} when _cron_should_run is False."""
        from worker.scan import scheduled_scan_job

        r = _make_redis()

        with patch("worker.scan_discover._cron_should_run", new_callable=AsyncMock, return_value=False):
            result = await scheduled_scan_job({"redis": r})

        assert result["status"] == "skipped"

    async def test_force_bypasses_cron_gate(self):
        """Manual runs pass force=True so the cron gate must not skip the job."""
        from worker.scan import scheduled_scan_job

        r = _make_redis()
        auto_discover_mock = AsyncMock(return_value={"discovered": 0})
        rescan_mock = AsyncMock(return_value={"status": "done", "total": 0})

        with (
            patch(
                "worker.scan_discover._cron_should_run", new_callable=AsyncMock, return_value=False
            ) as should_run_mock,
            patch("worker.scan_discover._cron_record", new_callable=AsyncMock),
            patch("worker.scan_discover.auto_discover_job", auto_discover_mock),
            patch("worker.scan_discover.rescan_library_job", rescan_mock),
            patch(
                "worker.scan_discover.sync_all_link_galleries",
                new_callable=AsyncMock,
                return_value={"checked": 0, "changed": 0},
                create=True,
            ),
        ):
            result = await scheduled_scan_job({"redis": r}, force=True)

        assert result["status"] == "done"
        should_run_mock.assert_not_awaited()
        auto_discover_mock.assert_awaited_once()
        rescan_mock.assert_awaited_once()

    async def test_normal_trigger_calls_discover_and_rescan(self):
        """When cron fires, both auto_discover_job and rescan_library_job are called."""
        from worker.scan import scheduled_scan_job

        r = _make_redis()

        auto_discover_mock = AsyncMock(return_value={"discovered": 0})
        rescan_mock = AsyncMock(return_value={"status": "done", "total": 0})

        with (
            patch("worker.scan_discover._cron_should_run", new_callable=AsyncMock, return_value=True),
            patch("worker.scan_discover._cron_record", new_callable=AsyncMock),
            patch("worker.scan_discover.auto_discover_job", auto_discover_mock),
            patch("worker.scan_discover.rescan_library_job", rescan_mock),
            patch(
                "worker.scan_discover.sync_all_link_galleries",
                new_callable=AsyncMock,
                return_value={"checked": 0, "changed": 0},
                create=True,
            ),
        ):
            result = await scheduled_scan_job({"redis": r})

        assert result["status"] == "done"
        auto_discover_mock.assert_awaited_once()
        rescan_mock.assert_awaited_once()

    async def test_records_cron_execution(self):
        """_cron_record should be called to record the scan outcome."""
        from worker.scan import scheduled_scan_job

        r = _make_redis()
        cron_record_mock = AsyncMock()

        with (
            patch("worker.scan_discover._cron_should_run", new_callable=AsyncMock, return_value=True),
            patch("worker.scan_discover._cron_record", cron_record_mock),
            patch("worker.scan_discover.auto_discover_job", new_callable=AsyncMock, return_value={"discovered": 0}),
            patch(
                "worker.scan_discover.rescan_library_job",
                new_callable=AsyncMock,
                return_value={"status": "done", "total": 0},
            ),
            patch(
                "worker.scan_discover.sync_all_link_galleries",
                new_callable=AsyncMock,
                return_value={"checked": 0, "changed": 0},
                create=True,
            ),
        ):
            await scheduled_scan_job({"redis": r})

        # Should have been called at least twice: once for "running", once for "ok"
        assert cron_record_mock.await_count >= 2
        record_statuses = [c.args[2] for c in cron_record_mock.call_args_list]
        assert "running" in record_statuses
        assert "ok" in record_statuses


# ---------------------------------------------------------------------------
# TestRescanByPathJob
# ---------------------------------------------------------------------------


class TestRescanByPathJob:
    """Tests for rescan_by_path_job(ctx, dir_path)."""

    async def test_no_matching_gallery_returns_no_gallery_found(self):
        """A path that matches no gallery triggers auto_discover and returns no_gallery_found."""
        from worker.scan import rescan_by_path_job

        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        none_res = MagicMock()
        none_res.scalar_one_or_none.return_value = None
        session.execute = AsyncMock(return_value=none_res)

        r = _make_redis()

        with (
            patch("worker.scan_paths.AsyncSessionLocal", return_value=session),
            patch("worker.scan_paths.settings") as mock_settings,
            patch("core.queue.enqueue", new_callable=AsyncMock) as mock_enqueue,
        ):
            mock_settings.data_library_path = "/data/library"
            result = await rescan_by_path_job({"redis": r}, dir_path="/some/external/path")

        assert result["status"] == "no_gallery_found"
        mock_enqueue.assert_awaited_with("auto_discover_job")

    async def test_gallery_found_by_library_path_delegates_to_rescan_gallery(self):
        """Path under data_library_path resolves gallery and delegates to rescan_gallery_job."""
        from worker.scan import rescan_by_path_job

        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        found_res = MagicMock()
        found_res.scalar_one_or_none.return_value = 77
        session.execute = AsyncMock(return_value=found_res)

        r = _make_redis()
        rescan_gallery_mock = AsyncMock(return_value={"status": "done", "gallery_id": 77})

        with (
            patch("worker.scan_paths.AsyncSessionLocal", return_value=session),
            patch("worker.scan_paths.settings") as mock_settings,
            patch("worker.scan_paths.rescan_gallery_job", rescan_gallery_mock),
        ):
            mock_settings.data_library_path = "/data/library"
            result = await rescan_by_path_job({"redis": r}, dir_path="/data/library/ehentai/12345")

        rescan_gallery_mock.assert_awaited_once_with({"redis": r}, 77)
        assert result["status"] == "done"

    async def test_gallery_found_by_blob_external_path(self):
        """Path not under library base falls back to the image-bound external path."""
        from worker.scan import rescan_by_path_job

        # Direct source-path and monitored-library discovery miss first; the
        # image external_path lookup then returns gallery_id 88.
        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        no_gallery_res = MagicMock()
        no_gallery_res.scalar_one_or_none.return_value = None
        found_res = MagicMock()
        found_res.scalar_one_or_none.return_value = 88
        session.execute = AsyncMock(side_effect=[no_gallery_res, found_res])

        r = _make_redis()
        rescan_gallery_mock = AsyncMock(return_value={"status": "done", "gallery_id": 88})

        with (
            patch("worker.scan_paths.AsyncSessionLocal", return_value=session),
            patch("worker.scan_paths._get_library_specs", new=AsyncMock(return_value=[])),
            patch("worker.scan_paths.settings") as mock_settings,
            patch("worker.scan_paths.rescan_gallery_job", rescan_gallery_mock),
        ):
            mock_settings.data_library_path = "/data/library"
            result = await rescan_by_path_job({"redis": r}, dir_path="/mnt/nas/manga_collection")

        rescan_gallery_mock.assert_awaited_once_with({"redis": r}, 88)
        assert result["status"] == "done"
        assert "images.external_path" in str(session.execute.await_args.args[0])


# ---------------------------------------------------------------------------
# Regression: edge case #95 — rescan must exclude trashed galleries
# ---------------------------------------------------------------------------


class TestRescanLibraryJobDeletedAtFilter:
    """rescan_library_job must not enqueue or process soft-deleted galleries — edge case #95."""

    async def test_rescan_library_job_gallery_id_query_excludes_deleted_at(self):
        """The initial gallery-ID SELECT must carry a deleted_at IS NULL clause — edge case #95.

        Before the fix, rescan_library_job fetched ALL gallery IDs with no
        deleted_at filter, causing trashed galleries to be included in the rescan.
        """
        from worker.scan import rescan_library_job

        session = _make_session(gallery_ids=[], galleries=[], images=[])
        r = _make_redis()

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("core.watcher.watcher_instance", None),
        ):
            await rescan_library_job({"redis": r})

        # The very first execute() call fetches gallery IDs.
        # Its argument must reference deleted_at so trashed rows are excluded.
        first_call = session.execute.call_args_list[0]
        stmt_str = str(first_call.args[0]).lower()
        assert "deleted_at" in stmt_str, "rescan_library_job must filter trashed galleries via deleted_at IS NULL"


class TestRescanLibraryPathJob:
    """Tests for rescan_library_path_job(ctx, library_path)."""

    @staticmethod
    def _session() -> AsyncMock:
        session = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        relevant = MagicMock()
        relevant.scalars.return_value.all.return_value = []
        session.execute = AsyncMock(return_value=relevant)
        return session

    async def _run(self, tmp_path, statuses: dict[str, str | None]):
        from worker.scan import _ImportRequest, _LibrarySpec, rescan_library_path_job

        for name in statuses:
            (tmp_path / name).mkdir()
            (tmp_path / name / "001.jpg").write_bytes(b"data")

        async def discover(_session, _spec, current):
            return _ImportRequest(gallery_id=7, source_dir=str(current), mode="link")

        async def existing_status(_session, rel_path):
            return statuses[rel_path]

        with (
            patch(
                "worker.scan_discover._get_library_specs",
                new_callable=AsyncMock,
                return_value=[_LibrarySpec(path=str(tmp_path), pattern="{title}", import_mode="link")],
            ),
            patch(
                "worker.scan_discover._existing_local_status",
                new_callable=AsyncMock,
                side_effect=existing_status,
                create=True,
            ),
            patch(
                "worker.scan_discover._discover_single_library_dir", new_callable=AsyncMock, side_effect=discover
            ) as discover_mock,
            patch("worker.scan_discover.AsyncSessionLocal", return_value=self._session()),
            patch("core.queue.enqueue", new_callable=AsyncMock) as enqueue,
        ):
            result = await rescan_library_path_job({"redis": _make_redis()}, str(tmp_path))

        discovered = sorted(call.args[2].name for call in discover_mock.await_args_list)
        imported = sorted(
            Path(call.kwargs["source_dir"]).name
            for call in enqueue.await_args_list
            if call.args[0] == "local_import_job"
        )
        return result, discovered, imported

    async def test_completed_existing_gallery_is_not_reimported(self, tmp_path):
        """One new folder must not replay local_import_job for the whole library."""
        result, discovered, imported = await self._run(tmp_path, {"existing": "complete", "brand_new": None})

        assert result["status"] == "done"
        assert discovered == ["brand_new"]
        assert imported == ["brand_new"]

    async def test_interrupted_import_is_still_replayed(self, tmp_path):
        """A gallery stranded on `importing` (HR-019) keeps its recovery path."""
        _, discovered, imported = await self._run(tmp_path, {"stranded": "importing"})

        assert discovered == ["stranded"]
        assert imported == ["stranded"]


class TestSyncAllLinkGalleries:
    async def test_every_live_link_gallery_gets_a_forced_sync(self):
        from services.link_sync import LinkSyncResult
        from worker.scan import sync_all_link_galleries

        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        ids = MagicMock()
        ids.scalars.return_value.all.return_value = [3, 4]
        session.execute = AsyncMock(return_value=ids)
        sync = AsyncMock(side_effect=[LinkSyncResult(status="synced", added=1), LinkSyncResult(status="unchanged")])

        with (
            patch("worker.scan_discover.AsyncSessionLocal", return_value=session),
            patch("worker.scan_discover.sync_link_gallery", sync),
        ):
            result = await sync_all_link_galleries({"redis": _make_redis()})

        assert result == {"checked": 2, "changed": 1}
        assert [call.args[0] for call in sync.await_args_list] == [3, 4]
        assert all(call.kwargs["force"] is True for call in sync.await_args_list)


# ---------------------------------------------------------------------------
# Pending link pages (no blob yet) must survive the rescans
# ---------------------------------------------------------------------------


def _make_pending_image(image_id: int, gallery_id: int, external_path: str | None, page_num: int = 1) -> MagicMock:
    """A pending link page: registered from the folder, not hashed yet."""
    img = _make_image(image_id=image_id, gallery_id=gallery_id, page_num=page_num, blob=None)
    img.blob = None
    img.blob_sha256 = None
    img.external_path = external_path
    return img


def _executed_sql(session) -> list[str]:
    return [" ".join(str(c.args[0]).split()).upper() for c in session.execute.call_args_list if c.args]


class TestPendingLinkPagesSurviveRescans:
    async def test_pending_page_with_existing_file_is_kept_by_library_rescan(self, tmp_path):
        from worker.scan import rescan_library_job

        root = tmp_path / "root"
        folder = root / "g"
        folder.mkdir(parents=True)
        (folder / "001.jpg").write_bytes(b"jpeg")
        img = _make_pending_image(1, 10, str(folder / "001.jpg"))
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="link", pages=1, library_path=str(root))
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
        ):
            result = await rescan_library_job({"redis": _make_redis()})

        assert result["status"] == "done"
        decrement.assert_not_awaited()
        statements = _executed_sql(session)
        assert not any(s.startswith("DELETE") for s in statements), statements
        assert gallery.pages == 1

    async def test_pending_page_with_missing_file_is_removed_without_decrement(self, tmp_path):
        from worker.scan import rescan_library_job

        root = tmp_path / "root"
        root.mkdir()
        (root / "keep.txt").write_text("root is available")
        img = _make_pending_image(1, 10, str(root / "g" / "gone.jpg"))
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="cas", pages=1, library_path=str(root))
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
        ):
            result = await rescan_library_job({"redis": _make_redis()})

        assert result["status"] == "done"
        decrement.assert_not_awaited()
        assert any(s.startswith("DELETE FROM IMAGES") for s in _executed_sql(session))
        assert gallery.pages == 0

    async def test_row_with_no_blob_and_no_external_path_is_still_an_orphan(self):
        from worker.scan import rescan_library_job

        img = _make_pending_image(1, 10, None)
        gallery = _make_gallery(gallery_id=10, import_mode="cas", pages=1)
        session = _make_session(gallery_ids=[10], galleries=[gallery], images=[img])

        with (
            patch("worker.scan_rescan_library.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_library.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("core.queue.enqueue", new_callable=AsyncMock),
            patch("core.watcher.watcher_instance", None),
        ):
            await rescan_library_job({"redis": _make_redis()})

        decrement.assert_not_awaited()
        assert any(s.startswith("DELETE FROM IMAGES") for s in _executed_sql(session))

    def _gallery_rescan_session(self, gallery, images, surviving):
        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.delete = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)

        def _res(rows):
            res = MagicMock()
            res.scalars.return_value.all.return_value = rows
            return res

        session.execute = AsyncMock(
            side_effect=[_res([]), _res(images), _res(surviving), _res(surviving)] + [MagicMock()] * 6
        )
        return session

    async def test_pending_page_with_existing_file_is_kept_by_gallery_rescan(self, tmp_path):
        from worker.scan import rescan_gallery_job

        root = tmp_path / "root"
        root.mkdir()
        (root / "001.jpg").write_bytes(b"jpeg")
        img = _make_pending_image(1, 10, str(root / "001.jpg"))
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="link", pages=1, library_path=str(root))
        gallery.source_path = str(tmp_path / "vanished-source")  # not a dir: legacy path
        session = self._gallery_rescan_session(gallery, [img], [img])

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("worker.scan_rescan_gallery.library_dir", return_value=tmp_path / "no-library-dir"),
            patch("core.queue.enqueue", new_callable=AsyncMock),
        ):
            result = await rescan_gallery_job({"redis": _make_redis()}, gallery_id=10)

        session.delete.assert_not_awaited()
        decrement.assert_not_awaited()
        assert result["removed"] == 0
        assert result["pages"] == 1

    async def test_pending_page_with_missing_file_is_removed_by_gallery_rescan_without_decrement(self, tmp_path):
        from worker.scan import rescan_gallery_job

        root = tmp_path / "root"
        root.mkdir()
        img = _make_pending_image(1, 10, str(root / "gone.jpg"))
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="cas", pages=1)
        session = self._gallery_rescan_session(gallery, [img], [])

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("worker.scan_rescan_gallery.library_dir", return_value=tmp_path / "no-library-dir"),
            patch("core.queue.enqueue", new_callable=AsyncMock),
        ):
            result = await rescan_gallery_job({"redis": _make_redis()}, gallery_id=10)

        session.delete.assert_awaited_with(img)
        decrement.assert_not_awaited()
        assert result["removed"] == 1

    async def test_vanished_link_source_is_held_by_gallery_rescan(self, tmp_path):
        """The watcher reaches this path when a folder's files are reported deleted."""
        from worker.scan import rescan_gallery_job

        root = tmp_path / "root"
        root.mkdir()
        (root / "other").mkdir()
        blob = _make_blob(sha="deadbeef", storage="external")
        img = _make_image(image_id=1, gallery_id=10, blob=blob)
        img.external_path = str(root / "gone" / "001.jpg")
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="link", pages=1, library_path=str(root))
        gallery.source_path = str(root / "gone")
        session = self._gallery_rescan_session(gallery, [img], [])

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock) as decrement,
            patch("worker.scan_vanished.invalidate_sources_cache", new_callable=AsyncMock),
        ):
            result = await rescan_gallery_job({"redis": _make_redis()}, gallery_id=10)

        assert result == {"status": "source_missing", "gallery_id": 10, "removed": 0, "added": 0, "pages": 1}
        session.delete.assert_not_awaited()
        decrement.assert_not_awaited()
        assert gallery.download_status == "missing"
        session.commit.assert_awaited()

    async def test_legacy_gallery_rescan_does_not_register_a_pending_files_twice(self, tmp_path):
        """A pending page has no sha to match on: the directory walk must
        recognise its file by path or it would insert a duplicate page."""
        from worker.scan import rescan_gallery_job

        library = tmp_path / "library" / "local" / "g"
        library.mkdir(parents=True)
        real = tmp_path / "files" / "001.jpg"
        real.parent.mkdir()
        real.write_bytes(b"jpeg")
        (library / "001.jpg").symlink_to(real)
        img = _make_pending_image(1, 10, str(real))
        gallery = _make_gallery(gallery_id=10, source="local", import_mode="link", pages=1, library_path=str(tmp_path))
        gallery.source_path = str(tmp_path / "vanished-source")
        session = self._gallery_rescan_session(gallery, [img], [img])

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.library_dir", return_value=library),
            patch("worker.scan_rescan_gallery.store_blob", new_callable=AsyncMock) as store,
            patch(
                "worker.scan_rescan_gallery._sha256",
                side_effect=AssertionError("pending file must not be re-registered"),
            ),
            patch("core.queue.enqueue", new_callable=AsyncMock),
        ):
            result = await rescan_gallery_job({"redis": _make_redis()}, gallery_id=10)

        store.assert_not_awaited()
        assert result["added"] == 0


class TestDirectoryWalksRunOffTheEventLoop:
    """Directory listings on the NFS data root stalled every job sharing the worker's loop."""

    @staticmethod
    def _spy_walk(threads: list[int]):
        import os
        import threading

        real_walk = os.walk

        def _walk(*args, **kwargs):
            threads.append(threading.get_ident())
            return real_walk(*args, **kwargs)

        return patch("worker.scan_common.os.walk", side_effect=_walk)

    @staticmethod
    def _spy_iterdir(threads: list[int], only: Path | None = None):
        import threading

        real_iterdir = Path.iterdir

        def _iterdir(self):
            if only is None or self == only:
                threads.append(threading.get_ident())
            return real_iterdir(self)

        return patch.object(Path, "iterdir", _iterdir)

    @staticmethod
    def _spy_stat(threads: list[int], only: Path):
        import threading

        real_stat = Path.stat

        def _stat(self, *args, **kwargs):
            if self == only:
                threads.append(threading.get_ident())
            return real_stat(self, *args, **kwargs)

        return patch.object(Path, "stat", _stat)

    @staticmethod
    def _simple_session() -> AsyncMock:
        session = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        res = MagicMock()
        res.scalars.return_value.all.return_value = []
        res.scalar_one_or_none.return_value = None
        session.execute = AsyncMock(return_value=res)
        return session

    async def test_rescan_gallery_lists_gallery_dir_off_the_event_loop(self):
        import threading

        from worker.scan import rescan_gallery_job

        gallery = _make_gallery(gallery_id=411, pages=0, download_status="complete")
        session = AsyncMock()
        session.get = AsyncMock(return_value=gallery)
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        results = []
        for _ in range(6):
            res = MagicMock()
            res.scalars.return_value.all.return_value = []
            results.append(res)
        session.execute = AsyncMock(side_effect=results)

        list_threads: list[int] = []

        def _iterdir():
            list_threads.append(threading.get_ident())
            return []

        fake_gallery_dir = MagicMock(spec=Path)
        fake_gallery_dir.exists.return_value = True
        fake_gallery_dir.is_dir.return_value = True
        fake_gallery_dir.iterdir.side_effect = _iterdir

        with (
            patch("worker.scan_rescan_gallery.AsyncSessionLocal", return_value=session),
            patch("worker.scan_rescan_gallery.library_dir", return_value=fake_gallery_dir),
            patch("worker.scan_rescan_gallery.decrement_ref_count", new_callable=AsyncMock),
        ):
            await rescan_gallery_job({"redis": _make_redis()}, gallery_id=411)

        assert len(list_threads) == 1
        assert threading.get_ident() not in list_threads

    async def test_auto_discover_walks_library_tree_off_the_event_loop(self, tmp_path):
        import threading

        from worker.scan import _LibrarySpec, auto_discover_job

        (tmp_path / "gallery").mkdir()
        (tmp_path / "gallery" / "001.jpg").write_bytes(b"data")
        (tmp_path / ".hidden").mkdir()
        (tmp_path / ".hidden" / "001.jpg").write_bytes(b"data")
        walk_threads: list[int] = []
        discovered_dirs: list[str] = []

        async def discover(_session, _spec, current):
            discovered_dirs.append(current.name)

        with (
            self._spy_walk(walk_threads),
            patch(
                "worker.scan_discover._get_library_specs",
                new_callable=AsyncMock,
                return_value=[_LibrarySpec(path=str(tmp_path), pattern="{title}", import_mode="link")],
            ),
            patch("worker.scan_discover._vanished_link_source_paths", new_callable=AsyncMock, return_value=[]),
            patch("worker.scan_discover._reconnect_vanished_gallery", new_callable=AsyncMock, return_value=None),
            patch("worker.scan_discover._discover_single_library_dir", new_callable=AsyncMock, side_effect=discover),
            patch("worker.scan_discover.AsyncSessionLocal", return_value=self._simple_session()),
            patch("core.queue.enqueue", new_callable=AsyncMock),
        ):
            await auto_discover_job({"redis": _make_redis()})

        assert len(walk_threads) == 1
        assert threading.get_ident() not in walk_threads
        assert discovered_dirs == ["gallery"]

    async def test_rescan_library_path_walks_library_tree_off_the_event_loop(self, tmp_path):
        import threading

        from worker.scan import _ImportRequest, _LibrarySpec, rescan_library_path_job

        (tmp_path / "gallery").mkdir()
        (tmp_path / "gallery" / "001.jpg").write_bytes(b"data")
        (tmp_path / ".hidden").mkdir()
        (tmp_path / ".hidden" / "001.jpg").write_bytes(b"data")
        walk_threads: list[int] = []
        discovered_dirs: list[str] = []

        async def discover(_session, _spec, current):
            discovered_dirs.append(current.name)
            return _ImportRequest(gallery_id=7, source_dir=str(current), mode="link")

        with (
            self._spy_walk(walk_threads),
            patch(
                "worker.scan_discover._get_library_specs",
                new_callable=AsyncMock,
                return_value=[_LibrarySpec(path=str(tmp_path), pattern="{title}", import_mode="link")],
            ),
            patch(
                "worker.scan_discover._existing_local_status", new_callable=AsyncMock, return_value=None, create=True
            ),
            patch("worker.scan_discover._discover_single_library_dir", new_callable=AsyncMock, side_effect=discover),
            patch("worker.scan_discover.AsyncSessionLocal", return_value=self._simple_session()),
            patch("core.queue.enqueue", new_callable=AsyncMock),
        ):
            await rescan_library_path_job({"redis": _make_redis()}, str(tmp_path))

        assert len(walk_threads) == 1
        assert threading.get_ident() not in walk_threads
        assert discovered_dirs == ["gallery"]

    async def test_reconcile_library_path_lists_destination_off_the_event_loop(self, tmp_path):
        import threading

        from worker.scan import reconcile_library_path_job

        destination = tmp_path / "dest"
        destination.mkdir()
        (destination / "001.jpg").write_bytes(b"data")
        list_threads: list[int] = []
        stat_threads: list[int] = []
        rescan = AsyncMock(return_value={"status": "done"})

        with (
            self._spy_iterdir(list_threads, only=destination),
            self._spy_stat(stat_threads, only=destination),
            patch("worker.scan_paths.AsyncSessionLocal", return_value=self._simple_session()),
            patch("worker.scan_paths.rescan_by_path_job", rescan),
        ):
            result = await reconcile_library_path_job(
                {"redis": _make_redis()}, [str(tmp_path / "old")], str(destination)
            )

        assert result == {"status": "done"}
        assert list_threads and threading.get_ident() not in list_threads
        assert stat_threads and threading.get_ident() not in stat_threads

    async def test_reconcile_library_path_unavailable_destination_is_stale(self, tmp_path):
        from worker.scan import reconcile_library_path_job

        result = await reconcile_library_path_job({"redis": _make_redis()}, [], str(tmp_path / "gone"))

        assert result["status"] == "stale"
        assert result["reason"] == "destination_unavailable"

    async def test_move_library_path_lists_destination_off_the_event_loop(self, tmp_path):
        import threading

        from worker.scan import _LibrarySpec, move_library_path_job

        destination = tmp_path / "dest"
        destination.mkdir()
        list_threads: list[int] = []

        with (
            self._spy_iterdir(list_threads, only=destination),
            patch(
                "worker.scan_move._get_library_specs",
                new_callable=AsyncMock,
                return_value=[_LibrarySpec(path=str(tmp_path), pattern="{title}", import_mode="link")],
            ),
            patch("worker.scan_move.AsyncSessionLocal", return_value=self._simple_session()),
        ):
            result = await move_library_path_job({"redis": _make_redis()}, str(tmp_path / "old"), str(destination))

        assert result["status"] == "ignored"
        assert result["reason"] == "no_media"
        assert len(list_threads) == 1
        assert threading.get_ident() not in list_threads

    async def test_rescan_by_path_lists_directory_off_the_event_loop(self, tmp_path):
        import threading

        from worker.scan import rescan_by_path_job

        target = tmp_path / "dir"
        target.mkdir()
        list_threads: list[int] = []

        with (
            self._spy_iterdir(list_threads, only=target),
            patch("worker.scan_paths.AsyncSessionLocal", return_value=self._simple_session()),
            patch("worker.scan_paths.settings", MagicMock(data_library_path=str(tmp_path / "lib"))),
            patch("core.queue.enqueue", new_callable=AsyncMock),
        ):
            result = await rescan_by_path_job({"redis": _make_redis()}, str(target))

        assert result["status"] == "no_gallery_found"
        assert len(list_threads) == 1
        assert threading.get_ident() not in list_threads

    async def test_rescan_by_path_unreadable_directory_counts_as_empty(self, tmp_path):
        from worker.scan import rescan_by_path_job

        target = tmp_path / "dir"
        target.mkdir()

        def _boom(self):
            raise OSError("stale handle")

        with (
            patch.object(Path, "iterdir", _boom),
            patch("worker.scan_paths.AsyncSessionLocal", return_value=self._simple_session()),
            patch("worker.scan_paths.settings", MagicMock(data_library_path=str(tmp_path / "lib"))),
            patch("core.queue.enqueue", new_callable=AsyncMock),
        ):
            result = await rescan_by_path_job({"redis": _make_redis()}, str(target))

        assert result["status"] == "no_gallery_found"
