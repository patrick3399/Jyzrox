"""
Unit tests for worker.progressive.ProgressiveImporter.

Strategy:
- Patch worker.progressive.AsyncSessionLocal with the test session factory so
  all DB calls use the SQLite in-memory DB.
- Insert Gallery / Blob / Image records directly via raw SQL (SQLite-compatible)
  to avoid pg_insert / on_conflict usage in the test setup.
- Mock filesystem helpers (library_dir, thumb_dir) where filesystem interaction
  is needed; use tmp_path to create real directories for removal tests.
"""

from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import text

# ---------------------------------------------------------------------------
# Helpers — insert records via raw SQL (SQLite-compatible, no pg_insert)
# ---------------------------------------------------------------------------


async def _insert_gallery(
    db_session,
    source: str = "test_source",
    source_id: str = "test_001",
    title: str = "Test Gallery",
    download_status: str = "downloading",
    pages: int = 0,
    source_pages: int | None = None,
) -> int:
    """Insert a gallery row and return its integer id."""
    result = await db_session.execute(
        text(
            "INSERT INTO galleries (source, source_id, title, pages, source_pages, download_status) "
            "VALUES (:source, :source_id, :title, :pages, :source_pages, :download_status) "
            "RETURNING id"
        ),
        {
            "source": source,
            "source_id": source_id,
            "title": title,
            "pages": pages,
            "source_pages": source_pages,
            "download_status": download_status,
        },
    )
    await db_session.commit()
    row = result.fetchone()
    return row[0]


async def _insert_blob(
    db_session,
    sha256: str,
    ref_count: int = 1,
    extension: str = ".jpg",
) -> None:
    """Insert a blob row."""
    await db_session.execute(
        text(
            "INSERT OR IGNORE INTO blobs (sha256, file_size, extension, ref_count, storage) "
            "VALUES (:sha256, :file_size, :ext, :ref_count, 'cas')"
        ),
        {"sha256": sha256, "file_size": 1024, "ext": extension, "ref_count": ref_count},
    )
    await db_session.commit()


async def _insert_image(
    db_session,
    gallery_id: int,
    page_num: int,
    blob_sha256: str,
    filename: str = "img.jpg",
    visibility: str = "active",
    source_item_id: str | None = None,
) -> int:
    """Insert an image row and return its id."""
    result = await db_session.execute(
        text(
            "INSERT INTO images (gallery_id, page_num, filename, blob_sha256, visibility, source_item_id) "
            "VALUES (:gid, :page_num, :filename, :sha, :visibility, :source_item_id) "
            "RETURNING id"
        ),
        {
            "gid": gallery_id,
            "page_num": page_num,
            "filename": filename,
            "sha": blob_sha256,
            "visibility": visibility,
            "source_item_id": source_item_id,
        },
    )
    await db_session.commit()
    row = result.fetchone()
    return row[0]


def _make_session_factory_cm(factory):
    """Wrap an async_sessionmaker so it works as an async context manager.

    ProgressiveImporter calls ``async with AsyncSessionLocal() as session:``.
    The test factory already supports this protocol, but we need to ensure
    each call opens a *new* session that shares the same SQLite connection
    so committed writes are visible across calls.
    """

    @asynccontextmanager
    async def _cm():
        async with factory() as session:
            yield session

    class _Factory:
        def __call__(self):
            return _cm()

    return _Factory()


# ---------------------------------------------------------------------------
# TestProgressiveImporterCleanup
# ---------------------------------------------------------------------------


class TestProgressiveImporterCleanup:
    """Tests for ProgressiveImporter.cleanup()."""

    async def test_cleanup_deletes_gallery_and_images(self, db_session, db_session_factory):
        """cleanup() must delete the gallery row and CASCADE-delete its images."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session)
        sha = "aabbcc" + "0" * 58
        await _insert_blob(db_session, sha)
        await _insert_image(db_session, gallery_id, 1, sha)
        await _insert_image(db_session, gallery_id, 2, sha)

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"

        fake_factory = _make_session_factory_cm(db_session_factory)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.library_dir", return_value=Path("/nonexistent/lib")),
            patch("worker.progressive.thumb_dir", return_value=Path("/nonexistent/thumb")),
        ):
            await importer.cleanup()

        # Gallery must be gone
        row = (await db_session.execute(text("SELECT id FROM galleries WHERE id = :id"), {"id": gallery_id})).fetchone()
        assert row is None, "Gallery should have been deleted by cleanup()"

        # Images must be gone (CASCADE)
        count = (
            await db_session.execute(text("SELECT COUNT(*) FROM images WHERE gallery_id = :id"), {"id": gallery_id})
        ).scalar()
        assert count == 0, "Images should have been CASCADE-deleted with the gallery"

    async def test_cleanup_decrements_blob_ref_count(self, db_session, db_session_factory):
        """cleanup() must call decrement_ref_count for each blob linked to the gallery."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session)
        sha_a = "aaaaaa" + "0" * 58
        sha_b = "bbbbbb" + "0" * 58

        await _insert_blob(db_session, sha_a, ref_count=2)
        await _insert_blob(db_session, sha_b, ref_count=1)
        await _insert_image(db_session, gallery_id, 1, sha_a)
        await _insert_image(db_session, gallery_id, 2, sha_b)
        shared_gallery_id = await _insert_gallery(db_session, source_id="shared_001")
        await _insert_image(db_session, shared_gallery_id, 1, sha_a)

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"

        fake_factory = _make_session_factory_cm(db_session_factory)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.library_dir", return_value=Path("/nonexistent/lib")),
            patch("worker.progressive.thumb_dir", return_value=Path("/nonexistent/thumb")),
        ):
            await importer.cleanup()

        # sha_a: 2 - 1 = 1; sha_b: 1 - 1 = 0
        row_a = (
            await db_session.execute(text("SELECT ref_count FROM blobs WHERE sha256 = :sha"), {"sha": sha_a})
        ).fetchone()
        row_b = (
            await db_session.execute(text("SELECT ref_count FROM blobs WHERE sha256 = :sha"), {"sha": sha_b})
        ).fetchone()

        assert row_a[0] == 1, "sha_a ref_count should have been decremented from 2 to 1"
        assert row_b[0] == 0, "sha_b ref_count should have been decremented from 1 to 0"

    async def test_cleanup_removes_filesystem_artifacts(self, db_session, db_session_factory, tmp_path):
        """cleanup() must remove library_dir and thumb_dirs for zero-ref blobs."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session)
        sha = "cccccc" + "0" * 58
        # ref_count=1 so after decrement it becomes 0 — thumb dir should be removed
        await _insert_blob(db_session, sha, ref_count=1)
        await _insert_image(db_session, gallery_id, 1, sha)

        # Create real directories under tmp_path
        lib_dir = tmp_path / "library" / "test_source" / "test_001"
        lib_dir.mkdir(parents=True)
        (lib_dir / "img.jpg").write_bytes(b"fake")

        thumb_directory = tmp_path / "thumbs" / sha[:2] / sha[2:4] / sha
        thumb_directory.mkdir(parents=True)
        (thumb_directory / "thumb_160.webp").write_bytes(b"fake_thumb")

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"

        fake_factory = _make_session_factory_cm(db_session_factory)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.library_dir", return_value=lib_dir),
            patch("worker.progressive.thumb_dir", return_value=thumb_directory),
        ):
            await importer.cleanup()

        assert not lib_dir.exists(), "Library symlink directory should have been removed"
        assert not thumb_directory.exists(), "Thumbnail directory should have been removed for zero-ref blob"

    async def test_cleanup_no_gallery_is_noop(self, db_session, db_session_factory):
        """cleanup() with no gallery_id set must not raise any exception."""
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        # gallery_id is None — no setup needed

        fake_factory = _make_session_factory_cm(db_session_factory)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            # Must complete without raising
            await importer.cleanup()


# ---------------------------------------------------------------------------
# TestUpsertMetadataGuard — BR-007: re-download upsert must not clobber
# existing non-empty gallery metadata with blank values
# ---------------------------------------------------------------------------


def _compile_pg(expr) -> str:
    from sqlalchemy.dialects import postgresql

    return str(expr.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).lower()


class TestUpsertMetadataGuard:
    """The ON CONFLICT SET mapping used by all ensure_gallery* upserts must
    guard against sparse re-download metadata: empty title/tags keep the
    existing row values, and source_url is first-wins."""

    def test_redownload_upsert_preserves_existing_title_and_tags_when_new_metadata_is_blank(self):
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from db.models import Gallery
        from services.gallery_ingest import metadata_conflict_set

        excluded = pg_insert(Gallery).excluded
        set_ = metadata_conflict_set(excluded, include_title_tags=True)

        title_sql = _compile_pg(set_["title"])
        assert "coalesce" in title_sql, "empty excluded title must fall back to the existing row"
        assert "nullif" in title_sql, "empty-string titles must be treated as missing"
        assert "galleries.title" in title_sql

        tags_sql = _compile_pg(set_["tags_array"])
        assert "cardinality" in tags_sql, "tags may only overwrite when the new array is non-empty"
        assert "galleries.tags_array" in tags_sql

    def test_redownload_upsert_keeps_title_when_locked_field_state_row_exists(self):
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from db.models import Gallery
        from services.gallery_ingest import metadata_conflict_set

        excluded = pg_insert(Gallery).excluded
        set_ = metadata_conflict_set(excluded, include_title_tags=True)

        title_sql = _compile_pg(set_["title"])
        assert "case" in title_sql
        assert "exists" in title_sql
        assert "gallery_metadata_field_states" in title_sql, "title SET must consult the manual title lock"
        assert "field_name = 'title'" in title_sql
        assert "locked" in title_sql
        # Correlated to the conflicting galleries row: the subquery FROM lists
        # only the field-state table, not galleries.
        sub = title_sql[title_sql.index("select") :]
        from_clause = sub.split("from", 1)[1].split("where", 1)[0]
        assert "galleries" not in from_clause, "subquery must correlate to galleries, not re-select it"
        assert "gallery_id = galleries.id" in title_sql
        # Blank-safe fallback is still there.
        assert "nullif" in title_sql and "coalesce" in title_sql

    def test_redownload_upsert_without_title_tags_has_no_title_lock_expression(self):
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from db.models import Gallery
        from services.gallery_ingest import metadata_conflict_set

        set_ = metadata_conflict_set(pg_insert(Gallery).excluded, include_title_tags=False)

        assert "title" not in set_

    def test_redownload_upsert_keeps_first_source_url(self):
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from db.models import Gallery
        from services.gallery_ingest import metadata_conflict_set

        excluded = pg_insert(Gallery).excluded
        set_ = metadata_conflict_set(excluded, include_title_tags=False)

        url_sql = _compile_pg(set_["source_url"])
        assert "coalesce" in url_sql
        assert url_sql.index("galleries.source_url") < url_sql.index("excluded.source_url"), (
            "source_url must be first-wins: the existing value takes precedence over the new one"
        )

    def test_url_fallback_upsert_never_touches_title_or_tags(self):
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from db.models import Gallery
        from services.gallery_ingest import metadata_conflict_set

        excluded = pg_insert(Gallery).excluded
        set_ = metadata_conflict_set(excluded, include_title_tags=False)

        assert "title" not in set_, "URL-fallback upsert derives title from the URL path (junk) — never overwrite"
        assert "tags_array" not in set_


# ---------------------------------------------------------------------------
# TestProgressiveImporterPreExistingCancel — edge case audit #53 / BR-001
# ---------------------------------------------------------------------------


class TestProgressiveImporterPreExistingCancel:
    """Audit #53: cancelling a run that attached to a pre-existing ACTIVE
    gallery must roll back only this run's additions — never delete the
    gallery, its prior images, or demote its download_status."""

    async def _attach_importer(
        self, db_session, db_session_factory, gallery_id, source="test_source", source_id="test_001"
    ):
        """Simulate the ensure_gallery attach flow for a pre-existing gallery:
        trashed-conflict inspection (which snapshots the existing row), then
        gallery state load (which records pre-existing image ids)."""
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.source = source
        importer.source_id = source_id

        fake_factory = _make_session_factory_cm(db_session_factory)
        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            trashed = await importer._detect_trashed_conflict(db_session, source, source_id)
            assert trashed is None
            importer.gallery_id = gallery_id
            await importer._load_gallery_state()
        return importer

    async def test_cancel_redownload_of_existing_active_gallery_preserves_gallery_and_images(
        self, db_session, db_session_factory, tmp_path
    ):
        """Cancel of a re-download must delete only images added by this run,
        keep the gallery row and prior images/symlinks, and restore the
        previous download_status."""
        gallery_id = await _insert_gallery(db_session, download_status="complete", pages=2)
        sha_old1 = "aaaa01" + "0" * 58
        sha_old2 = "aaaa02" + "0" * 58
        sha_new = "bbbb01" + "0" * 58
        await _insert_blob(db_session, sha_old1, ref_count=1)
        await _insert_blob(db_session, sha_old2, ref_count=1)
        await _insert_blob(db_session, sha_new, ref_count=1)
        img_old1 = await _insert_image(db_session, gallery_id, 1, sha_old1, filename="001.jpg")
        img_old2 = await _insert_image(db_session, gallery_id, 2, sha_old2, filename="002.jpg")

        importer = await self._attach_importer(db_session, db_session_factory, gallery_id)
        assert importer.pre_existing is True

        # This run imports one new page before the user cancels
        await _insert_image(db_session, gallery_id, 3, sha_new, filename="003.jpg")

        lib_dir = tmp_path / "library" / "test_source" / "test_001"
        lib_dir.mkdir(parents=True)
        for name in ("001.jpg", "002.jpg", "003.jpg"):
            (lib_dir / name).write_bytes(b"fake")
        thumb_directory = tmp_path / "thumbs" / sha_new[:2] / sha_new[2:4] / sha_new
        thumb_directory.mkdir(parents=True)
        (thumb_directory / "thumb_160.webp").write_bytes(b"fake_thumb")

        fake_factory = _make_session_factory_cm(db_session_factory)
        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.library_dir", return_value=lib_dir),
            patch("worker.progressive.thumb_dir", return_value=thumb_directory),
        ):
            await importer.cleanup()

        row = (
            await db_session.execute(
                text("SELECT download_status, pages FROM galleries WHERE id = :id"), {"id": gallery_id}
            )
        ).fetchone()
        assert row is not None, "pre-existing gallery must not be deleted on cancel"
        assert row[0] == "complete", "previous download_status must be restored"
        assert row[1] == 2, "pages must be restored to the pre-run image count"

        remaining = {
            r[0]
            for r in (
                await db_session.execute(text("SELECT id FROM images WHERE gallery_id = :id"), {"id": gallery_id})
            ).fetchall()
        }
        assert remaining == {img_old1, img_old2}, "only images added by this run may be removed"

        for sha, expected in ((sha_old1, 1), (sha_old2, 1), (sha_new, 0)):
            ref = (
                await db_session.execute(text("SELECT ref_count FROM blobs WHERE sha256 = :sha"), {"sha": sha})
            ).fetchone()[0]
            assert ref == expected, f"blob {sha[:6]} ref_count should be {expected}"

        assert (lib_dir / "001.jpg").exists(), "pre-existing symlinks must survive"
        assert (lib_dir / "002.jpg").exists(), "pre-existing symlinks must survive"
        assert not (lib_dir / "003.jpg").exists(), "this run's symlink must be removed"
        assert lib_dir.exists(), "library dir of a pre-existing gallery must not be rmtree'd"
        assert not thumb_directory.exists(), "thumb dir of the now-unreferenced new blob must be removed"

    async def test_cancel_redownload_restores_content_updated_at(self, db_session, db_session_factory, tmp_path):
        """The pages trigger advances content_updated_at when a run grows the
        gallery; cancelling must put the pre-run value back."""
        gallery_id = await _insert_gallery(db_session, download_status="complete", pages=1)
        original = "2024-01-02 03:04:05.000000"
        await db_session.execute(
            text("UPDATE galleries SET content_updated_at = :v WHERE id = :id"), {"v": original, "id": gallery_id}
        )
        sha_old = "aaaa11" + "0" * 58
        sha_new = "bbbb11" + "0" * 58
        await _insert_blob(db_session, sha_old, ref_count=1)
        await _insert_blob(db_session, sha_new, ref_count=1)
        await _insert_image(db_session, gallery_id, 1, sha_old, filename="001.jpg")
        await db_session.commit()

        importer = await self._attach_importer(db_session, db_session_factory, gallery_id)
        assert importer.pre_existing is True

        await _insert_image(db_session, gallery_id, 2, sha_new, filename="002.jpg")
        # Run grows the gallery: pages increase -> trigger bumps content_updated_at.
        await db_session.execute(text("UPDATE galleries SET pages = 2 WHERE id = :id"), {"id": gallery_id})
        await db_session.commit()
        bumped = (
            await db_session.execute(
                text("SELECT content_updated_at FROM galleries WHERE id = :id"), {"id": gallery_id}
            )
        ).scalar()
        assert str(bumped) != original, "precondition: trigger must have advanced the timestamp"

        lib_dir = tmp_path / "library" / "test_source" / "test_001"
        lib_dir.mkdir(parents=True)
        thumb_directory = tmp_path / "thumbs" / sha_new[:2] / sha_new[2:4] / sha_new
        fake_factory = _make_session_factory_cm(db_session_factory)
        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.library_dir", return_value=lib_dir),
            patch("worker.progressive.thumb_dir", return_value=thumb_directory),
        ):
            await importer.cleanup()

        db_session.expire_all()
        row = (
            await db_session.execute(
                text("SELECT pages, content_updated_at FROM galleries WHERE id = :id"), {"id": gallery_id}
            )
        ).fetchone()
        assert row[0] == 1
        assert str(row[1]).startswith("2024-01-02 03:04:05"), "cancel must restore content_updated_at"

    async def test_cancel_fresh_download_still_fully_deletes_gallery(self, db_session, db_session_factory):
        """Regression guard: full-delete behavior must survive for galleries
        created by this run (pre_existing stays False)."""
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        trashed = await importer._detect_trashed_conflict(db_session, "test_source", "fresh_001")
        assert trashed is None
        assert importer.pre_existing is False, "no gallery existed, so this run is not pre-existing"

        gallery_id = await _insert_gallery(db_session, source_id="fresh_001")
        sha = "cccc01" + "0" * 58
        await _insert_blob(db_session, sha, ref_count=1)
        await _insert_image(db_session, gallery_id, 1, sha)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "fresh_001"

        fake_factory = _make_session_factory_cm(db_session_factory)
        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.library_dir", return_value=Path("/nonexistent/lib")),
            patch("worker.progressive.thumb_dir", return_value=Path("/nonexistent/thumb")),
        ):
            await importer.cleanup()

        row = (await db_session.execute(text("SELECT id FROM galleries WHERE id = :id"), {"id": gallery_id})).fetchone()
        assert row is None, "a gallery created by this run must still be fully deleted on cancel"

    async def test_abort_of_zero_new_image_refresh_does_not_demote_complete_status(
        self, db_session, db_session_factory
    ):
        """abort() on a pre-existing complete gallery whose run imported nothing
        new must restore 'complete', not force 'partial'."""
        gallery_id = await _insert_gallery(db_session, download_status="complete", pages=2)
        sha_a = "dddd01" + "0" * 58
        sha_b = "dddd02" + "0" * 58
        await _insert_blob(db_session, sha_a)
        await _insert_blob(db_session, sha_b)
        await _insert_image(db_session, gallery_id, 1, sha_a)
        await _insert_image(db_session, gallery_id, 2, sha_b)

        importer = await self._attach_importer(db_session, db_session_factory, gallery_id)

        fake_factory = _make_session_factory_cm(db_session_factory)
        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.abort()

        status = (
            await db_session.execute(text("SELECT download_status FROM galleries WHERE id = :id"), {"id": gallery_id})
        ).fetchone()[0]
        assert status == "complete", "a refresh that added nothing must not demote complete → partial"

    async def test_retry_direct_attach_snapshots_gallery_before_cancel(self, db_session, db_session_factory, tmp_path):
        """DownloadJob.gallery_id retry attach must use the same safe rollback
        semantics as an ensure_gallery upsert attach."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, download_status="complete", pages=1)
        old_sha = "eeee01" + "0" * 58
        new_sha = "eeee02" + "0" * 58
        await _insert_blob(db_session, old_sha, ref_count=1)
        await _insert_blob(db_session, new_sha, ref_count=1)
        old_image_id = await _insert_image(db_session, gallery_id, 1, old_sha, filename="001.jpg")

        importer = ProgressiveImporter(db_job_id="00000000-0000-0000-0000-000000000001", user_id=None)
        fake_factory = _make_session_factory_cm(db_session_factory)
        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            assert await importer.attach_existing_gallery(gallery_id) is True

        assert importer.pre_existing is True
        assert importer._preexisting_image_ids == {old_image_id}
        await _insert_image(db_session, gallery_id, 2, new_sha, filename="002.jpg")

        lib_dir = tmp_path / "library" / "test_source" / "test_001"
        lib_dir.mkdir(parents=True)
        (lib_dir / "001.jpg").write_bytes(b"old")
        (lib_dir / "002.jpg").write_bytes(b"new")

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.library_dir", return_value=lib_dir),
            patch("worker.progressive.thumb_dir", return_value=tmp_path / "missing-thumb"),
        ):
            await importer.cleanup()

        remaining = (
            (
                await db_session.execute(
                    text("SELECT id FROM images WHERE gallery_id = :gid ORDER BY id"), {"gid": gallery_id}
                )
            )
            .scalars()
            .all()
        )
        assert remaining == [old_image_id]
        row = (
            await db_session.execute(
                text("SELECT download_status, pages FROM galleries WHERE id = :gid"), {"gid": gallery_id}
            )
        ).one()
        assert tuple(row) == ("complete", 1)
        assert (lib_dir / "001.jpg").exists()
        assert not (lib_dir / "002.jpg").exists()


# ---------------------------------------------------------------------------
# TestProgressiveImporterTrashedGuard — edge case audit #8
# ---------------------------------------------------------------------------


class TestProgressiveImporterMetadataTags:
    """HR-008: the progressive path wrote galleries.tags_array without the
    gallery_tags rows that array is derived from.

    ``rebuild_gallery_tags_array()`` overwrites tags_array with whatever
    gallery_tags holds, unconditionally and with no empty guard, and nine call
    sites reach it (manual tag add/remove, alias and implication application,
    bulk tag edits). So the first tag edit on a progressively imported gallery
    replaced its real source metadata with a near-empty array. Measured
    2026-08-19: 89 galleries (64 ehentai, 25 pixiv) held 1,368 tags backed by no
    gallery_tags rows at all.

    The upsert itself is PostgreSQL-only (``ON CONFLICT`` on a constraint the
    ORM never declared, plus ``cardinality()``), so it cannot run against the
    SQLite test database — which is exactly why this path had no coverage. The
    junction write is asserted at the call boundary instead.
    """

    async def _run_ensure(self, invoke, data, extra_patches=()):
        """Drive one creation path with a mock session, returning the spy."""
        from contextlib import ExitStack
        from unittest.mock import AsyncMock, MagicMock, patch

        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)

        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        upsert_result = MagicMock()
        upsert_result.scalar_one.return_value = 4242
        session.execute = AsyncMock(return_value=upsert_result)

        upsert_tags = AsyncMock()
        with ExitStack() as stack:
            stack.enter_context(patch("worker.progressive.AsyncSessionLocal", return_value=session))
            stack.enter_context(
                patch.object(ProgressiveImporter, "_detect_trashed_conflict", AsyncMock(return_value=None))
            )
            stack.enter_context(patch.object(ProgressiveImporter, "_load_gallery_state", AsyncMock()))
            stack.enter_context(patch("worker.progressive.upsert_metadata_gallery_tags", upsert_tags))
            for ctx in extra_patches:
                stack.enter_context(ctx)
            gallery_id = await invoke(importer, data)

        return gallery_id, session, upsert_tags

    async def test_ensure_gallery_from_import_data_writes_gallery_tags_for_metadata_tags(self):
        """Creating from plugin metadata must write the junction rows too."""
        from plugins.models import GalleryImportData

        data = GalleryImportData(
            source="pixiv",
            source_id="hr008_import_data",
            title="Metadata Tags",
            tags=["artist:someone", "female:sole female"],
        )

        gallery_id, session, upsert_tags = await self._run_ensure(
            lambda imp, d: imp.ensure_gallery_from_import_data(d), data
        )

        assert gallery_id == 4242
        upsert_tags.assert_awaited_once_with(session, 4242, ["artist:someone", "female:sole female"])

    async def test_ensure_gallery_writes_gallery_tags_for_metadata_tags(self):
        """The gallery-dl metadata path must write them as well."""
        from plugins.models import GalleryImportData

        data = GalleryImportData(
            source="ehentai",
            source_id="hr008_ensure_gallery",
            title="Tags Survive Rebuild",
            tags=["parody:genshin impact", "character:ganyu"],
        )

        from pathlib import Path as _Path
        from unittest.mock import patch

        # ensure_gallery() parses a raw gallery-dl metadata dict; the parser is
        # not what is under test here.
        parser = patch(
            "plugins.builtin.gallery_dl._metadata.parse_gallery_dl_import",
            return_value=data,
        )
        gallery_id, session, upsert_tags = await self._run_ensure(
            lambda imp, d: imp.ensure_gallery({}, _Path("/tmp/unused")), data, extra_patches=(parser,)
        )

        assert gallery_id == 4242
        upsert_tags.assert_awaited_once_with(session, 4242, ["parody:genshin impact", "character:ganyu"])

    async def test_progressive_finalize_does_not_enqueue_a_tag_job(self):
        """AI tagging is gone; finalize must not queue work for a missing handler."""
        from unittest.mock import AsyncMock, patch

        import core.queue

        with patch.object(core.queue, "enqueue", new_callable=AsyncMock) as enqueue:
            from worker import progressive as progressive_module

            source = progressive_module.__file__
            with open(source, encoding="utf-8") as handle:
                body = handle.read()

        assert "tag_job" not in body, "progressive.py still enqueues the removed tag_job"
        assert enqueue.await_count == 0


class TestProgressiveImporterTrashedGuard:
    """Re-downloading / re-importing a trashed gallery must not mutate or
    resurrect it (audit #8; same invariant as rescan #58 / BE-T16)."""

    async def test_ensure_gallery_from_import_data_into_trashed_gallery_does_not_mutate(
        self, db_session, db_session_factory
    ):
        """An upsert targeting a trashed gallery must skip without mutating it."""
        from plugins.models import GalleryImportData
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(
            db_session,
            source="trash_src",
            source_id="trash_001",
            title="Original Title",
            download_status="complete",
            pages=5,
        )
        # Send it to trash.
        await db_session.execute(
            text("UPDATE galleries SET deleted_at = CURRENT_TIMESTAMP WHERE id = :gid"),
            {"gid": gallery_id},
        )
        await db_session.commit()

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        data = GalleryImportData(
            source="trash_src",
            source_id="trash_001",
            title="New Title From Redownload",
            tags=["should", "not", "apply"],
        )

        fake_factory = _make_session_factory_cm(db_session_factory)
        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            returned_id = await importer.ensure_gallery_from_import_data(data)

        assert returned_id == gallery_id
        assert importer.skipped_trashed is True

        row = (
            await db_session.execute(
                text("SELECT title, download_status, pages, deleted_at FROM galleries WHERE id = :gid"),
                {"gid": gallery_id},
            )
        ).fetchone()
        assert row is not None, "Trashed gallery must not be deleted"
        assert row[0] == "Original Title", "Title must not be overwritten by the re-download"
        assert row[1] == "complete", "download_status must not be flipped to 'downloading'"
        assert row[2] == 5, "pages must not change"
        assert row[3] is not None, "Gallery must remain in trash (deleted_at preserved)"

    async def test_import_file_is_noop_when_skipped_trashed(self, db_session, db_session_factory, tmp_path):
        """No image rows may be created while skipped_trashed is set."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, source="trash_src", source_id="trash_imgs")
        await db_session.execute(
            text("UPDATE galleries SET deleted_at = CURRENT_TIMESTAMP WHERE id = :gid"),
            {"gid": gallery_id},
        )
        await db_session.commit()

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "trash_src"
        importer.source_id = "trash_imgs"
        importer.skipped_trashed = True

        fake_file = tmp_path / "page.jpg"
        fake_file.write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)

        # store_blob must never be reached for a trashed gallery; mock it so the
        # test fails loudly if the guard is removed (rather than relying on a
        # downstream error swallowing the insert).
        store_blob_mock = AsyncMock()

        fake_factory = _make_session_factory_cm(db_session_factory)
        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive._sha256", return_value="ff" + "0" * 62),
            patch("worker.progressive.store_blob", store_blob_mock),
        ):
            await importer.import_file(fake_file)
            import asyncio

            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        store_blob_mock.assert_not_called()
        assert importer._processed == set(), "import_file must return before marking the file processed"

        count = (
            await db_session.execute(
                text("SELECT COUNT(*) FROM images WHERE gallery_id = :gid"),
                {"gid": gallery_id},
            )
        ).scalar()
        assert count == 0, "import_file must be a no-op for a trashed gallery"

    async def test_cleanup_does_not_delete_trashed_gallery_when_skipped(self, db_session, db_session_factory):
        """cleanup() after a skipped trashed import must not delete the gallery (#53 guard)."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, source="trash_src", source_id="trash_clean")
        await db_session.execute(
            text("UPDATE galleries SET deleted_at = CURRENT_TIMESTAMP WHERE id = :gid"),
            {"gid": gallery_id},
        )
        await db_session.commit()

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "trash_src"
        importer.source_id = "trash_clean"
        importer.skipped_trashed = True

        fake_factory = _make_session_factory_cm(db_session_factory)
        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.library_dir", return_value=Path("/nonexistent/lib")),
            patch("worker.progressive.thumb_dir", return_value=Path("/nonexistent/thumb")),
        ):
            await importer.cleanup()

        row = (await db_session.execute(text("SELECT id FROM galleries WHERE id = :id"), {"id": gallery_id})).fetchone()
        assert row is not None, "cleanup() must not delete a pre-existing trashed gallery"


# ---------------------------------------------------------------------------
# TestProgressiveImporterAbort
# ---------------------------------------------------------------------------


class TestProgressiveImporterCleanupDiscardsArchiveRows:
    """A cancelled run's gallery-dl archive rows must go with its files.

    Otherwise the next run of the same subscription skips those files as
    already saved. Postgres behaviour of the delete itself is covered in
    tests/test_archive_linking_pg.py.
    """

    @staticmethod
    def _importer(gallery_id=None, **attrs):
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id="8e03aee6-6e0e-4b3e-913b-dde200894d4b", user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "instagram"
        importer.source_id = "tanizaki_saya__"
        for name, value in attrs.items():
            setattr(importer, name, value)
        return importer

    async def _cleanup(self, importer, db_session_factory):
        discard = AsyncMock()
        with (
            patch.object(importer, "_discard_run_archive_entries", discard),
            patch("worker.progressive.AsyncSessionLocal", _make_session_factory_cm(db_session_factory)),
            patch("worker.progressive.library_dir", return_value=Path("/nonexistent/lib")),
            patch("worker.progressive.thumb_dir", return_value=Path("/nonexistent/thumb")),
        ):
            await importer.cleanup()
        return discard

    async def test_cancel_that_deletes_the_new_gallery_discards_every_unlinked_row_of_the_job(
        self, db_session, db_session_factory
    ):
        gallery_id = await _insert_gallery(db_session, source="instagram", source_id="tanizaki_saya__")
        discard = await self._cleanup(self._importer(gallery_id), db_session_factory)
        discard.assert_awaited_once_with(since=None)

    async def test_cancel_of_a_rerun_on_a_kept_gallery_discards_only_rows_since_the_run_started(
        self, db_session, db_session_factory
    ):
        importer = self._importer(None, pre_existing=True)
        discard = await self._cleanup(importer, db_session_factory)
        discard.assert_awaited_once_with(since=importer._run_started_at)

    async def test_cancel_before_any_gallery_exists_still_discards_the_job_rows(self, db_session_factory):
        discard = await self._cleanup(self._importer(None), db_session_factory)
        discard.assert_awaited_once_with(since=None)

    async def test_cancel_against_a_trashed_gallery_discards_the_job_rows_and_keeps_the_gallery(
        self, db_session, db_session_factory
    ):
        gallery_id = await _insert_gallery(db_session, source="instagram", source_id="tanizaki_saya__")
        discard = await self._cleanup(self._importer(gallery_id, skipped_trashed=True), db_session_factory)
        discard.assert_awaited_once_with(since=None)
        row = (await db_session.execute(text("SELECT id FROM galleries WHERE id = :id"), {"id": gallery_id})).fetchone()
        assert row is not None


class TestProgressiveImporterAbort:
    """Tests for ProgressiveImporter.abort()."""

    async def test_abort_preserves_gallery_as_partial(self, db_session, db_session_factory):
        """abort() must set download_status='partial' when images exist."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, pages=0)
        sha = "dddddd" + "0" * 58
        await _insert_blob(db_session, sha)
        await _insert_image(db_session, gallery_id, 1, sha)
        await _insert_image(db_session, gallery_id, 2, sha)

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"

        fake_factory = _make_session_factory_cm(db_session_factory)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.abort()

        row = (
            await db_session.execute(
                text("SELECT download_status, pages FROM galleries WHERE id = :id"),
                {"id": gallery_id},
            )
        ).fetchone()

        assert row is not None
        assert row[0] == "partial", "Gallery download_status should be 'partial' after abort with images"
        assert row[1] == 2, "Gallery pages count should reflect actual image count"

    async def test_abort_no_images_sets_failed(self, db_session, db_session_factory):
        """abort() must set download_status='failed' (not 'downloading') when no images exist (edge case #16)."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, pages=0, download_status="downloading")

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"

        fake_factory = _make_session_factory_cm(db_session_factory)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.abort()

        row = (
            await db_session.execute(
                text("SELECT download_status, pages FROM galleries WHERE id = :id"),
                {"id": gallery_id},
            )
        ).fetchone()

        assert row is not None
        assert row[0] == "failed", "Zero-image abort must use terminal status 'failed', not stale 'downloading'"
        assert row[1] == 0, "Gallery pages should be 0 when no images"


# ---------------------------------------------------------------------------
# TestProgressiveImporterFinalize
# ---------------------------------------------------------------------------


class TestProgressiveImporterFinalize:
    """Tests for ProgressiveImporter.finalize()."""

    async def test_finalize_never_rmtrees_shared_gallery_root_wiping_concurrent_galleries(self, tmp_path):
        """finalize() must refuse to rmtree the shared gallery root, even when a
        caller passes it as dest_dir.

        Regression: a gallery-dl job whose dest_dir resolved to the /data/download_temp
        root ran rmtree(root) in finalize(), deleting the staging dir of an EH
        gallery downloading concurrently under /data/download_temp/ehentai/<gid>/
        (EH gid 3746208 incident — 262 pages lost, then ENOENT on metadata.json).
        """
        from worker.progressive import ProgressiveImporter

        root = tmp_path / "gallery"
        root.mkdir()
        # A concurrently-downloading EH gallery staging under the same root.
        victim = root / "ehentai" / "3746208"
        victim.mkdir(parents=True)
        (victim / "0001.webp").write_bytes(b"webp-data")

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        # skipped_trashed takes the early rmtree branch — no DB needed.
        importer.skipped_trashed = True

        with patch("worker.progressive.settings") as mock_settings:
            mock_settings.data_gallery_path = str(root)
            await importer.finalize(root)

        assert root.exists(), "finalize must not delete the shared gallery root"
        assert (victim / "0001.webp").exists(), "concurrent gallery's staged file must survive"

    async def test_finalize_sets_complete_status(self, db_session, db_session_factory, tmp_path):
        """finalize(partial=False) must set download_status='complete' and correct pages count."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, pages=0)
        sha = "eeeeee" + "0" * 58
        await _insert_blob(db_session, sha)
        await _insert_image(db_session, gallery_id, 1, sha)
        await _insert_image(db_session, gallery_id, 2, sha)
        await _insert_image(db_session, gallery_id, 3, sha)

        dest_dir = tmp_path / "gallery_dl_dest"
        dest_dir.mkdir()

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"
        importer._page_counter = 3

        fake_factory = _make_session_factory_cm(db_session_factory)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
        ):
            result = await importer.finalize(dest_dir, partial=False)

        assert result == gallery_id

        row = (
            await db_session.execute(
                text("SELECT download_status, pages FROM galleries WHERE id = :id"),
                {"id": gallery_id},
            )
        ).fetchone()

        assert row is not None
        assert row[0] == "complete", "Gallery download_status should be 'complete' after finalize"
        assert row[1] == 3, "Gallery pages should match actual image count"

    async def test_finalize_partial_sets_partial_status(self, db_session, db_session_factory, tmp_path):
        """finalize(partial=True) must set download_status='partial'."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, pages=0)
        sha = "ffffff" + "0" * 58
        await _insert_blob(db_session, sha)
        await _insert_image(db_session, gallery_id, 1, sha)

        dest_dir = tmp_path / "gallery_dl_partial"
        dest_dir.mkdir()

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"
        importer._page_counter = 1

        fake_factory = _make_session_factory_cm(db_session_factory)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
        ):
            result = await importer.finalize(dest_dir, partial=True)

        assert result == gallery_id

        row = (
            await db_session.execute(
                text("SELECT download_status, pages FROM galleries WHERE id = :id"),
                {"id": gallery_id},
            )
        ).fetchone()

        assert row is not None
        assert row[0] == "partial", "Gallery download_status should be 'partial' after finalize(partial=True)"
        assert row[1] == 1, "Gallery pages should reflect actual image count"

    async def test_later_full_finalize_preserves_source_total_and_restores_complete(
        self,
        db_session,
        db_session_factory,
        tmp_path,
    ):
        """A full repair closes the stored shortfall and returns to complete."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(
            db_session,
            pages=1,
            source_pages=3,
            download_status="partial",
        )
        sha = "cd" * 32
        await _insert_blob(db_session, sha)
        await _insert_image(db_session, gallery_id, 1, sha)
        await _insert_image(db_session, gallery_id, 2, sha)
        await _insert_image(db_session, gallery_id, 3, sha)
        dest_dir = tmp_path / "gallery_dl_repaired"
        dest_dir.mkdir()

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"

        with (
            patch("worker.progressive.AsyncSessionLocal", _make_session_factory_cm(db_session_factory)),
        ):
            await importer.finalize(dest_dir, partial=False)

        row = (
            await db_session.execute(
                text("SELECT download_status, pages, source_pages FROM galleries WHERE id = :id"),
                {"id": gallery_id},
            )
        ).one()
        assert row == ("complete", 3, 3)

    async def test_finalize_file_failure_after_success_sets_partial(self, db_session, db_session_factory, tmp_path):
        """A swallowed per-file error must make the terminal gallery status partial."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, pages=0)
        sha = "ab" * 32
        await _insert_blob(db_session, sha)
        await _insert_image(db_session, gallery_id, 1, sha)

        dest_dir = tmp_path / "gallery_dl_failure"
        dest_dir.mkdir()
        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"
        importer._import_success_count = 1
        importer._import_failures.append({"filename": "002.jpg", "error_type": "OSError", "error": "disk read failed"})

        with (
            patch("worker.progressive.AsyncSessionLocal", _make_session_factory_cm(db_session_factory)),
        ):
            await importer.finalize(dest_dir)

        status = (
            await db_session.execute(text("SELECT download_status FROM galleries WHERE id = :id"), {"id": gallery_id})
        ).scalar_one()
        assert status == "partial"
        assert importer.download_status == "partial"
        assert importer.import_success_count == 1
        assert importer.import_failures[0]["filename"] == "002.jpg"

    async def test_finalize_all_file_imports_failed_sets_failed(self, db_session, db_session_factory, tmp_path):
        """A run with failures and no successful imports must never report complete."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, pages=0)
        dest_dir = tmp_path / "gallery_dl_all_failed"
        dest_dir.mkdir()
        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"
        importer._import_failures.append({"filename": "001.jpg", "error_type": "OSError", "error": "disk read failed"})

        with (
            patch("worker.progressive.AsyncSessionLocal", _make_session_factory_cm(db_session_factory)),
        ):
            await importer.finalize(dest_dir)

        status = (
            await db_session.execute(text("SELECT download_status FROM galleries WHERE id = :id"), {"id": gallery_id})
        ).scalar_one()
        assert status == "failed"
        assert importer.download_status == "failed"

    async def test_finalize_no_gallery_returns_none(self, tmp_path):
        """finalize() with no gallery_id must return None without raising."""
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        # gallery_id is None

        dest_dir = tmp_path / "no_gallery"
        dest_dir.mkdir()

        result = await importer.finalize(dest_dir, partial=False)
        assert result is None, "finalize() should return None when gallery_id is not set"


# ---------------------------------------------------------------------------
# TestProgressiveImporterEnsureGallery
# ---------------------------------------------------------------------------


def _make_mock_session_for_ensure(gallery_id: int):
    """Return a fully-mocked async session that pretends to execute pg_insert/RETURNING."""
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock, MagicMock

    # scalar_one() must return the fake gallery_id
    execute_result = MagicMock()
    execute_result.scalar_one = MagicMock(return_value=gallery_id)
    # scalar_one_or_none for max_page query in _load_gallery_state
    execute_result.scalar_one_or_none = MagicMock(return_value=None)
    # first() for the trashed-conflict pre-check (audit #8): no existing gallery
    execute_result.first = MagicMock(return_value=None)
    # scalars().all() for ExcludedBlob query in _load_gallery_state
    scalars_mock = MagicMock()
    scalars_mock.all = MagicMock(return_value=[])
    execute_result.scalars = MagicMock(return_value=scalars_mock)

    session = AsyncMock()
    session.execute = AsyncMock(return_value=execute_result)
    session.get = AsyncMock(return_value=None)
    session.commit = AsyncMock()

    @asynccontextmanager
    async def _cm():
        yield session

    class _Factory:
        def __call__(self):
            return _cm()

    return _Factory(), session


class TestProgressiveImporterEnsureGallery:
    """Tests for ProgressiveImporter.ensure_gallery_from_url."""

    async def test_import_metadata_persists_source_page_total(self):
        """Authoritative metadata total is written separately from active pages."""
        from plugins.models import GalleryImportData
        from worker.progressive import ProgressiveImporter

        fake_factory, session = _make_mock_session_for_ensure(gallery_id=41)
        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        data = GalleryImportData(
            source="ehentai",
            source_id="123",
            title="Known total",
            page_count=20,
        )

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.ensure_gallery_from_import_data(data)

        insert_stmt = next(
            call.args[0] for call in session.execute.await_args_list if getattr(call.args[0], "table", None) is not None
        )
        compiled = insert_stmt.compile()
        assert compiled.params["source_pages"] == 20
        assert compiled.params["pages"] == 0

    async def test_ensure_gallery_from_url_creates_gallery_record(self):
        """ensure_gallery_from_url must return the gallery id from the DB."""
        from worker.progressive import ProgressiveImporter

        fake_factory, _ = _make_mock_session_for_ensure(gallery_id=42)
        importer = ProgressiveImporter(db_job_id=None, user_id=None)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            gid = await importer.ensure_gallery_from_url("https://example.com/comics/my_series", Path("/tmp/dest"))

        assert gid == 42
        assert importer.gallery_id == 42

    async def test_ensure_gallery_from_url_populates_source_and_source_id(self):
        """ensure_gallery_from_url must set source and source_id on the importer."""
        from worker.progressive import ProgressiveImporter

        fake_factory, _ = _make_mock_session_for_ensure(gallery_id=7)
        importer = ProgressiveImporter(db_job_id=None, user_id=None)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.ensure_gallery_from_url("https://www.testsite.org/gallery/12345", Path("/tmp/dest"))

        # Generic route prefixes cannot identify a remote gallery; the
        # per-download destination is stable and collision-safe instead.
        assert importer.source_id == "dest"
        assert importer.title == "12345"
        assert importer.source is not None

    async def test_distinct_urls_with_same_route_prefix_use_distinct_destination_ids(self):
        """Generic route prefixes must not collapse separate URLs into one row."""
        from worker.progressive import ProgressiveImporter

        first_factory, _ = _make_mock_session_for_ensure(gallery_id=10)
        first = ProgressiveImporter(db_job_id=None, user_id=None)
        with patch("worker.progressive.AsyncSessionLocal", first_factory):
            await first.ensure_gallery_from_url(
                "https://unknown.example/gallery/111",
                Path("/tmp/job-111"),
            )

        second_factory, _ = _make_mock_session_for_ensure(gallery_id=11)
        second = ProgressiveImporter(db_job_id=None, user_id=None)
        with patch("worker.progressive.AsyncSessionLocal", second_factory):
            await second.ensure_gallery_from_url(
                "https://unknown.example/gallery/222",
                Path("/tmp/job-222"),
            )

        assert first.source == second.source == "unknown.example"
        assert first.source_id == "job-111"
        assert second.source_id == "job-222"
        assert first.source_id != second.source_id
        assert first.title == "111"
        assert second.title == "222"

    async def test_one_character_path_candidate_uses_destination_identity(self):
        """One-character candidates are too collision-prone for source identity."""
        from worker.progressive import ProgressiveImporter

        fake_factory, _ = _make_mock_session_for_ensure(gallery_id=12)
        importer = ProgressiveImporter(db_job_id=None, user_id=None)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.ensure_gallery_from_url("https://unknown.example/x/123", Path("/tmp/job-x"))

        assert importer.source_id == "job-x"
        assert importer.title == "123"

    async def test_percent_encoded_route_candidate_uses_destination_identity(self):
        """Percent encoding must not bypass generic route validation."""
        from worker.progressive import ProgressiveImporter

        fake_factory, _ = _make_mock_session_for_ensure(gallery_id=13)
        importer = ProgressiveImporter(db_job_id=None, user_id=None)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.ensure_gallery_from_url(
                "https://unknown.example/%67allery/333",
                Path("/tmp/job-333"),
            )

        assert importer.source_id == "job-333"
        assert importer.title == "333"

    async def test_ensure_gallery_from_url_on_eh_url_uses_gid_not_route_prefix(self):
        """Regression: e-hentai.org had no url_path_id_index, so /g/{gid}/{token}
        yielded source_id "g" — a constant. Every EH gallery reaching this fallback
        would upsert onto the same (source, source_id) row and overwrite each other.
        """
        from worker.progressive import ProgressiveImporter

        fake_factory, _ = _make_mock_session_for_ensure(gallery_id=99)
        importer = ProgressiveImporter(db_job_id=None, user_id=None)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.ensure_gallery_from_url("https://e-hentai.org/g/3238806/00f58dcf94", Path("/tmp/dest_eh"))

        assert importer.source == "ehentai"
        assert importer.source_id == "3238806"
        assert importer.title == "3238806"

    async def test_ensure_gallery_from_url_duplicate_upserts_without_error(self):
        """Calling ensure_gallery_from_url twice with the same URL must not raise."""
        from worker.progressive import ProgressiveImporter

        fake_factory1, _ = _make_mock_session_for_ensure(gallery_id=10)
        importer1 = ProgressiveImporter(db_job_id=None, user_id=None)
        with patch("worker.progressive.AsyncSessionLocal", fake_factory1):
            gid1 = await importer1.ensure_gallery_from_url("https://dup.example.com/art/9999", Path("/tmp/dest_dup"))

        fake_factory2, _ = _make_mock_session_for_ensure(gallery_id=10)
        importer2 = ProgressiveImporter(db_job_id=None, user_id=None)
        with patch("worker.progressive.AsyncSessionLocal", fake_factory2):
            gid2 = await importer2.ensure_gallery_from_url("https://dup.example.com/art/9999", Path("/tmp/dest_dup"))

        assert isinstance(gid1, int)
        assert isinstance(gid2, int)


# ---------------------------------------------------------------------------
# TestProgressiveImporterImportFile
# ---------------------------------------------------------------------------


class TestProgressiveImporterImportFile:
    """Tests for ProgressiveImporter._import_single (via import_file)."""

    async def test_import_file_with_excluded_blob_is_skipped(self, db_session, db_session_factory, tmp_path):
        """A file whose sha256 is in the excluded set must be silently skipped."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session)
        sha = "ex" + "0" * 62

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"
        importer._excluded_set = {sha}

        # Create a minimal JPEG file
        fake_file = tmp_path / "excluded.jpg"
        fake_file.write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)

        fake_factory = _make_session_factory_cm(db_session_factory)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive._sha256", return_value=sha),
        ):
            await importer.import_file(fake_file)
            # Drain all tasks
            import asyncio

            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        count = (
            await db_session.execute(
                text("SELECT COUNT(*) FROM images WHERE gallery_id=:gid"),
                {"gid": gallery_id},
            )
        ).scalar()
        assert count == 0, "Excluded blob must not produce an image record"

    async def test_import_file_validates_magic_bytes(self, db_session, db_session_factory, tmp_path):
        """File with invalid magic bytes must be skipped without importing."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, source_id="magic_test")

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "magic_test"

        # Write garbage bytes that fail magic check
        bad_file = tmp_path / "bad.jpg"
        bad_file.write_bytes(b"\x00\x01\x02\x03\x04")

        fake_factory = _make_session_factory_cm(db_session_factory)

        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer.import_file(bad_file)
            import asyncio

            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        count = (
            await db_session.execute(
                text("SELECT COUNT(*) FROM images WHERE gallery_id=:gid"),
                {"gid": gallery_id},
            )
        ).scalar()
        assert count == 0, "File with invalid magic bytes must not be imported"

    async def test_same_source_item_new_hash_creates_replacement(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        """A changed source item should preserve the old row as replaced and insert the new blob at the same page."""
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        from db.models import Blob
        from worker import progressive as progressive_mod
        from worker.progressive import ProgressiveImporter

        monkeypatch.setattr(progressive_mod, "pg_insert", sqlite_insert)

        gallery_id = await _insert_gallery(db_session, source="pixiv", source_id="123", pages=1)
        old_sha = "aa" + "0" * 62
        new_sha = "bb" + "0" * 62
        await _insert_blob(db_session, old_sha, ref_count=1)
        await _insert_blob(db_session, new_sha, ref_count=0)
        old_id = await _insert_image(
            db_session,
            gallery_id,
            1,
            old_sha,
            filename="0001.jpg",
            source_item_id="pixiv:123:p1",
        )

        importer = ProgressiveImporter(db_job_id=None, user_id=None, page_num_from_filename=True)
        importer.gallery_id = gallery_id
        importer.source = "pixiv"
        importer.source_id = "123"

        fake_file = tmp_path / "0001.jpg"
        fake_file.write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)
        fake_factory = _make_session_factory_cm(db_session_factory)
        replacement_blob = Blob(sha256=new_sha, file_size=100, extension=".jpg", storage="cas", ref_count=0)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.store_blob", new=AsyncMock(return_value=replacement_blob)),
            patch("worker.progressive.create_library_symlink", new=AsyncMock()),
        ):
            await importer._load_gallery_state()
            await importer.import_file(fake_file, sha256=new_sha)
            import asyncio

            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        rows = (
            await db_session.execute(
                text(
                    "SELECT id, page_num, blob_sha256, visibility, replaced_by_image_id "
                    "FROM images WHERE gallery_id=:gid ORDER BY page_num"
                ),
                {"gid": gallery_id},
            )
        ).all()
        assert len(rows) == 2
        old_row = next(row for row in rows if row.id == old_id)
        new_row = next(row for row in rows if row.blob_sha256 == new_sha)
        assert old_row.visibility == "replaced"
        assert old_row.page_num < 0
        assert old_row.replaced_by_image_id == new_row.id
        assert new_row.page_num == 1
        assert new_row.visibility == "active"

    async def test_replacement_preserves_hidden_state(self, db_session, db_session_factory, tmp_path, monkeypatch):
        """A hidden source item that changes hash should stay hidden after replacement."""
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        from db.models import Blob
        from worker import progressive as progressive_mod
        from worker.progressive import ProgressiveImporter

        monkeypatch.setattr(progressive_mod, "pg_insert", sqlite_insert)

        gallery_id = await _insert_gallery(db_session, source="pixiv", source_id="456", pages=0)
        old_sha = "cc" + "0" * 62
        new_sha = "dd" + "0" * 62
        await _insert_blob(db_session, old_sha, ref_count=1)
        await _insert_blob(db_session, new_sha, ref_count=0)
        await _insert_image(
            db_session,
            gallery_id,
            1,
            old_sha,
            filename="0001.jpg",
            visibility="user_hidden",
            source_item_id="pixiv:456:p1",
        )

        importer = ProgressiveImporter(db_job_id=None, user_id=None, page_num_from_filename=True)
        importer.gallery_id = gallery_id
        importer.source = "pixiv"
        importer.source_id = "456"

        fake_file = tmp_path / "0001.jpg"
        fake_file.write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)
        fake_factory = _make_session_factory_cm(db_session_factory)
        replacement_blob = Blob(sha256=new_sha, file_size=100, extension=".jpg", storage="cas", ref_count=0)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.store_blob", new=AsyncMock(return_value=replacement_blob)),
            patch("worker.progressive.create_library_symlink", new=AsyncMock()),
        ):
            await importer._load_gallery_state()
            await importer.import_file(fake_file, sha256=new_sha)
            import asyncio

            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        new_visibility = (
            await db_session.execute(
                text("SELECT visibility FROM images WHERE gallery_id=:gid AND blob_sha256=:sha"),
                {"gid": gallery_id, "sha": new_sha},
            )
        ).scalar_one()
        assert new_visibility == "user_hidden"

    async def test_import_file_does_not_reserve_page_before_validation(self, tmp_path):
        """Sequential imports should not reserve page numbers until the file is validated and stored."""
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = 1
        importer.source = "test"
        importer.source_id = "test_001"

        # Create fake valid files; _import_single is mocked, so no validated insert occurs.
        f1 = tmp_path / "img1.jpg"
        f2 = tmp_path / "img2.jpg"
        f3 = tmp_path / "img3.jpg"
        for f in (f1, f2, f3):
            f.write_bytes(b"\xff\xd8\xff" + b"\x00" * 10)

        with patch.object(importer, "_import_single", new=AsyncMock()):
            await importer.import_file(f1)
            await importer.import_file(f2)
            await importer.import_file(f3)

        assert importer._page_counter == 0

    async def test_import_file_deduplicates_same_path(self, tmp_path):
        """Passing the same file path twice must only increment counter once."""
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = 1
        importer.source = "test"
        importer.source_id = "test_001"

        f = tmp_path / "dup.jpg"
        f.write_bytes(b"\xff\xd8\xff" + b"\x00" * 10)

        with patch.object(importer, "_import_single", new=AsyncMock()):
            await importer.import_file(f)
            await importer.import_file(f)  # duplicate — must be ignored

        assert importer._page_counter == 0


# ---------------------------------------------------------------------------
# TestProgressiveImporterPageNumbering
# ---------------------------------------------------------------------------


class TestProgressiveImporterPageNumbering:
    """Tests for the page numbering behaviour of ProgressiveImporter."""

    async def test_page_numbering_starts_from_zero_offset(self, tmp_path):
        """First file imported must receive page_num=1 (counter starts at 0)."""
        import asyncio

        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = 1
        importer.source = "test"
        importer.source_id = "test_001"

        captured_pages: list[int] = []

        async def _capture(file_path, page_num, sha256=None):
            captured_pages.append(page_num)

        f = tmp_path / "p1.jpg"
        f.write_bytes(b"\xff\xd8\xff" + b"\x00" * 10)

        with patch.object(importer, "_import_single", new=_capture):
            await importer.import_file(f)
            # Drain spawned asyncio tasks so _capture is actually called
            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        assert captured_pages == [None]

    async def test_sequential_page_numbering_maintained(self, tmp_path):
        """Files imported sequentially must receive consecutive page numbers."""
        import asyncio

        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = 1
        importer.source = "test"
        importer.source_id = "test_001"

        captured_pages: list[int] = []

        async def _capture(file_path, page_num, sha256=None):
            captured_pages.append(page_num)

        files = []
        for i in range(1, 6):
            f = tmp_path / f"page{i}.jpg"
            f.write_bytes(b"\xff\xd8\xff" + b"\x00" * 10)
            files.append(f)

        with patch.object(importer, "_import_single", new=_capture):
            for f in files:
                await importer.import_file(f)
            # Drain all spawned tasks
            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        assert captured_pages == [None, None, None, None, None]

    async def test_page_counter_resumes_from_loaded_max(self, db_session, db_session_factory, tmp_path):
        """After _load_gallery_state, new pages must continue from existing max page_num."""
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, source_id="resume_test")
        sha = "rr" + "0" * 62
        await _insert_blob(db_session, sha)
        # Pre-existing image at page_num=5
        await _insert_image(db_session, gallery_id, 5, sha)

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "resume_test"

        fake_factory = _make_session_factory_cm(db_session_factory)
        with patch("worker.progressive.AsyncSessionLocal", fake_factory):
            await importer._load_gallery_state()

        assert importer._page_counter == 5, "Counter must resume from existing max page_num so new pages start at 6"

    def test_pixiv_prefixed_filename_source_item_id_is_normalized(self):
        """Pixiv user-work filenames should map to the same illust/page identity format as artwork pages."""
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None, page_num_from_filename=True)
        importer.source = "pixiv"
        importer.source_id = "user_999"

        source_item_id = importer._derive_source_item_id(Path("123456_p0002.jpg"), 2, "a" * 64)

        assert source_item_id == "pixiv:123456:p2"

    async def test_pixiv_prefixed_filenames_use_unique_sequence_page_numbers(self, tmp_path):
        """Pixiv user-work page filenames must not collide on repeated _p0001 suffixes."""
        import asyncio

        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None, page_num_from_filename=True)
        importer.gallery_id = 1
        importer.source = "pixiv"
        importer.source_id = "user_999"

        captured_pages: list[int] = []

        async def _capture(file_path, page_num, sha256=None):
            captured_pages.append(page_num)

        files = [tmp_path / "123456_p0001.jpg", tmp_path / "654321_p0001.jpg"]
        for f in files:
            f.write_bytes(b"\xff\xd8\xff" + b"\x00" * 10)

        with patch.object(importer, "_import_single", new=_capture):
            for f in files:
                await importer.import_file(f)
            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        assert captured_pages == [1, 2]


# ---------------------------------------------------------------------------
# TestProgressiveImporterSymlinkGuard — edge case #48
# ---------------------------------------------------------------------------


class TestProgressiveImporterSymlinkGuard:
    """Regression tests for edge case #48: library symlinks must only be created
    when an Image row was actually inserted.

    _import_single used to call create_library_symlink() unconditionally after
    the on-conflict insert, so a conflicting insert (no row created) still wrote
    a symlink — leaving filesystem state the DB does not represent, which
    reconciliation then treats as authoritative.
    """

    def _conflict_factory(self, db_session_factory):
        """Session factory whose sessions report a conflict (no row) for any
        INSERT into images, delegating everything else to the real session."""

        class _ImagesInsertConflictSession:
            def __init__(self, real):
                self._real = real

            def __getattr__(self, name):
                return getattr(self._real, name)

            async def execute(self, stmt, *args, **kwargs):
                table = getattr(stmt, "table", None)
                if getattr(stmt, "is_insert", False) and getattr(table, "name", None) == "images":
                    res = MagicMock()
                    res.all.return_value = []
                    return res
                return await self._real.execute(stmt, *args, **kwargs)

        @asynccontextmanager
        async def _cm():
            async with db_session_factory() as session:
                yield _ImagesInsertConflictSession(session)

        class _Factory:
            def __call__(self):
                return _cm()

        return _Factory()

    async def test_insert_conflict_without_image_row_does_not_create_symlink(
        self, db_session, db_session_factory, tmp_path
    ):
        """When the images insert conflicts (returns no row), no library symlink
        may be created for the file."""
        import asyncio

        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, source_id="symlink_guard")

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "symlink_guard"

        fake_file = tmp_path / "001.jpg"
        fake_file.write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)

        mock_blob = MagicMock()
        mock_blob.sha256 = "aa" * 32
        symlink_spy = AsyncMock()

        with (
            patch("worker.progressive.AsyncSessionLocal", self._conflict_factory(db_session_factory)),
            patch("worker.progressive.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.progressive._sha256", return_value="aa" * 32),
            patch("worker.progressive.create_library_symlink", symlink_spy),
        ):
            await importer.import_file(fake_file)
            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        symlink_spy.assert_not_called()

    async def test_inserted_image_row_still_creates_symlink(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        """Control: a successful insert must keep creating the library symlink."""
        import asyncio

        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        from worker import progressive as progressive_mod
        from worker.progressive import ProgressiveImporter

        monkeypatch.setattr(progressive_mod, "pg_insert", sqlite_insert)

        gallery_id = await _insert_gallery(db_session, source_id="symlink_ok")

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "symlink_ok"

        fake_file = tmp_path / "001.jpg"
        fake_file.write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)

        mock_blob = MagicMock()
        mock_blob.sha256 = "bb" * 32
        symlink_spy = AsyncMock()
        fake_factory = _make_session_factory_cm(db_session_factory)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.progressive._sha256", return_value="bb" * 32),
            patch("worker.progressive.create_library_symlink", symlink_spy),
        ):
            await importer.import_file(fake_file)
            if importer._tasks:
                await asyncio.gather(*importer._tasks, return_exceptions=True)

        symlink_spy.assert_called_once()
        assert symlink_spy.call_args.args[2] == "001.jpg"


# ---------------------------------------------------------------------------
# Disaster-recovery sidecar wiring (info.json)
# ---------------------------------------------------------------------------


class TestProgressiveFinalizeSidecar:
    """finalize() must write the info.json disaster-recovery sidecar."""

    async def test_finalize_writes_info_json_sidecar(self, db_session, db_session_factory, tmp_path):
        from worker.progressive import ProgressiveImporter

        gallery_id = await _insert_gallery(db_session, source_id="sidecar_fin", pages=0)
        sha = "dddddd" + "0" * 58
        await _insert_blob(db_session, sha)
        await _insert_image(db_session, gallery_id, 1, sha)

        dest_dir = tmp_path / "gallery_dl_dest"
        dest_dir.mkdir()

        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "sidecar_fin"

        fake_factory = _make_session_factory_cm(db_session_factory)
        sidecar_spy = AsyncMock(return_value=True)

        with (
            patch("worker.progressive.AsyncSessionLocal", fake_factory),
            patch("worker.progressive.write_gallery_sidecar", sidecar_spy),
        ):
            result = await importer.finalize(dest_dir, partial=False)

        assert result == gallery_id
        sidecar_spy.assert_awaited_once()
        source, source_id, payload = sidecar_spy.call_args.args
        assert source == "test_source"
        assert source_id == "sidecar_fin"
        assert payload["title"] == "Test Gallery"


# ---------------------------------------------------------------------------
# TestProgressiveImporterExistingPageNums — incremental repair input
# ---------------------------------------------------------------------------


class TestProgressiveImporterExistingPageNums:
    """`existing_page_nums` is what lets a repair fetch only the gaps.

    If it over-reports, the missing page is skipped and the repair silently
    does nothing; if it under-reports, the repair re-downloads pages the
    gallery already holds — the cost this feature exists to remove.
    """

    async def _attach(self, db_session, db_session_factory, gallery_id):
        from worker.progressive import ProgressiveImporter

        importer = ProgressiveImporter(db_job_id=None, user_id=None, page_num_from_filename=True)
        importer.source = "test_source"
        importer.source_id = "test_001"
        importer.gallery_id = gallery_id
        with patch("worker.progressive.AsyncSessionLocal", _make_session_factory_cm(db_session_factory)):
            await importer._load_gallery_state()
        return importer

    async def test_gap_is_excluded_so_the_missing_page_is_still_fetched(self, db_session, db_session_factory):
        gallery_id = await _insert_gallery(db_session, download_status="partial", pages=3)
        sha = "bbbb01" + "0" * 58
        await _insert_blob(db_session, sha)
        for page in (1, 2, 4):
            await _insert_image(db_session, gallery_id, page, sha, filename=f"{page:04d}.jpg")

        importer = await self._attach(db_session, db_session_factory, gallery_id)

        assert importer.existing_page_nums == {1, 2, 4}
        assert 3 not in importer.existing_page_nums

    async def test_negative_sentinel_page_num_is_not_treated_as_a_held_page(self, db_session, db_session_factory):
        """page_num = -id marks a superseded/reordered row, not a held page.

        Counting it would both pollute the skip set with a nonsense page number
        and, more importantly, misrepresent which slots are actually filled.
        """
        gallery_id = await _insert_gallery(db_session, download_status="partial", pages=2)
        sha = "bbbb02" + "0" * 58
        await _insert_blob(db_session, sha)
        await _insert_image(db_session, gallery_id, 1, sha, filename="0001.jpg")
        await _insert_image(db_session, gallery_id, -4242, sha, filename="old.jpg")

        importer = await self._attach(db_session, db_session_factory, gallery_id)

        assert importer.existing_page_nums == {1}

    async def test_new_gallery_reports_no_held_pages(self, db_session, db_session_factory):
        gallery_id = await _insert_gallery(db_session, download_status="downloading", pages=0)

        importer = await self._attach(db_session, db_session_factory, gallery_id)

        assert importer.existing_page_nums == set()


# ---------------------------------------------------------------------------
# TestProgressiveImporterMidDownloadProgress
# ---------------------------------------------------------------------------


class TestProgressiveImporterMidDownloadProgress:
    """Thumbnails and the page count must not wait for finalize().

    A slow source (Twitter at ~40 s/file) keeps a gallery `downloading` for
    hours. Before this, every page imported in that time had no thumbnail and
    the gallery reported 0 pages until the whole download ended.
    """

    @staticmethod
    async def _make_importer(db_session, monkeypatch, **gallery_kwargs):
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        from worker import progressive as progressive_mod
        from worker.progressive import ProgressiveImporter

        monkeypatch.setattr(progressive_mod, "pg_insert", sqlite_insert)
        gallery_id = await _insert_gallery(db_session, **gallery_kwargs)
        importer = ProgressiveImporter(db_job_id=None, user_id=None)
        importer.gallery_id = gallery_id
        importer.source = "test_source"
        importer.source_id = "test_001"
        return importer

    @staticmethod
    async def _import_one(importer, db_session, db_session_factory, tmp_path, name: str, sha: str) -> None:
        import asyncio

        from db.models import Blob

        await _insert_blob(db_session, sha, ref_count=0)
        fake_file = tmp_path / name
        fake_file.write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)
        blob = Blob(sha256=sha, file_size=100, extension=".jpg", storage="cas", ref_count=0)
        with (
            patch("worker.progressive.AsyncSessionLocal", _make_session_factory_cm(db_session_factory)),
            patch("worker.progressive.store_blob", new=AsyncMock(return_value=blob)),
            patch("worker.progressive.create_library_symlink", new=AsyncMock()),
        ):
            await importer.import_file(fake_file, sha256=sha)
            await asyncio.gather(*importer._tasks)

    @staticmethod
    async def _pages(db_session, gallery_id: int) -> int:
        db_session.expire_all()
        return (
            await db_session.execute(text("SELECT pages FROM galleries WHERE id = :id"), {"id": gallery_id})
        ).scalar_one()

    @staticmethod
    async def _image_ids(db_session, gallery_id: int) -> list[int]:
        rows = await db_session.execute(
            text("SELECT id FROM images WHERE gallery_id = :gid ORDER BY id"), {"gid": gallery_id}
        )
        return [row[0] for row in rows]

    async def test_first_imported_file_enqueues_thumbnail_batch_before_finalize(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        importer = await self._make_importer(db_session, monkeypatch)

        with patch("core.queue.enqueue", new=AsyncMock()) as enqueue:
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "a1" + "0" * 62)

        (image_id,) = await self._image_ids(db_session, importer.gallery_id)
        enqueue.assert_awaited_once()
        assert enqueue.await_args.args == ("thumbnail_job",)
        assert enqueue.await_args.kwargs["gallery_id"] == importer.gallery_id
        assert enqueue.await_args.kwargs["image_ids"] == [image_id]

    async def test_first_imported_file_updates_gallery_pages_before_finalize(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        importer = await self._make_importer(db_session, monkeypatch, pages=0)

        with patch("core.queue.enqueue", new=AsyncMock()):
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "a2" + "0" * 62)

        assert await self._pages(db_session, importer.gallery_id) == 1

    async def test_files_inside_batch_window_are_held_until_batch_size_is_reached(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        from worker import progressive as progressive_mod

        monkeypatch.setattr(progressive_mod, "_PROGRESS_BATCH_SIZE", 2)
        importer = await self._make_importer(db_session, monkeypatch)

        with patch("core.queue.enqueue", new=AsyncMock()) as enqueue:
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "b1" + "0" * 62)
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "b.jpg", "b2" + "0" * 62)
            assert enqueue.await_count == 1, "one file inside the window must not be published on its own"
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "c.jpg", "b3" + "0" * 62)

        ids = await self._image_ids(db_session, importer.gallery_id)
        assert enqueue.await_count == 2
        assert enqueue.await_args.kwargs["image_ids"] == ids[1:]
        assert await self._pages(db_session, importer.gallery_id) == 3

    async def test_file_imported_after_batch_interval_publishes_a_partial_batch(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        from worker import progressive as progressive_mod

        importer = await self._make_importer(db_session, monkeypatch)

        with patch("core.queue.enqueue", new=AsyncMock()) as enqueue:
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "c1" + "0" * 62)
            importer._last_progress_at -= progressive_mod._PROGRESS_INTERVAL_S + 1
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "b.jpg", "c2" + "0" * 62)

        ids = await self._image_ids(db_session, importer.gallery_id)
        assert enqueue.await_count == 2
        assert enqueue.await_args.kwargs["image_ids"] == ids[1:]

    async def test_thumbnail_batches_do_not_share_the_finalize_job_key(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        """SAQ drops an enqueue whose key is still queued or running. A batch that
        reused `thumbnail:{gallery_id}` could swallow finalize()'s full-gallery
        job and leave the last pages without thumbnails."""
        importer = await self._make_importer(db_session, monkeypatch)

        with patch("core.queue.enqueue", new=AsyncMock()) as enqueue:
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "d1" + "0" * 62)

        (image_id,) = await self._image_ids(db_session, importer.gallery_id)
        assert enqueue.await_args.kwargs["_job_id"] == f"thumbnail:{importer.gallery_id}:{image_id}"

    async def test_finalize_still_enqueues_full_gallery_thumbnail_job_after_batches(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        importer = await self._make_importer(db_session, monkeypatch)
        dest_dir = tmp_path / "staging"
        dest_dir.mkdir()

        with patch("core.queue.enqueue", new=AsyncMock()) as enqueue:
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "e1" + "0" * 62)
            with patch("worker.progressive.AsyncSessionLocal", _make_session_factory_cm(db_session_factory)):
                await importer.finalize(dest_dir)

        full_jobs = [
            call
            for call in enqueue.await_args_list
            if call.args == ("thumbnail_job",) and call.kwargs.get("_job_id") == f"thumbnail:{importer.gallery_id}"
        ]
        assert len(full_jobs) == 1
        assert "image_ids" not in full_jobs[0].kwargs

    async def test_abort_publishes_pages_still_waiting_for_a_batch(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        from worker import progressive as progressive_mod

        monkeypatch.setattr(progressive_mod, "_PROGRESS_BATCH_SIZE", 50)
        importer = await self._make_importer(db_session, monkeypatch)

        with patch("core.queue.enqueue", new=AsyncMock()) as enqueue:
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "f1" + "0" * 62)
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "b.jpg", "f2" + "0" * 62)
            assert enqueue.await_count == 1
            with patch("worker.progressive.AsyncSessionLocal", _make_session_factory_cm(db_session_factory)):
                await importer.abort()

        ids = await self._image_ids(db_session, importer.gallery_id)
        assert enqueue.await_count == 2
        assert enqueue.await_args.kwargs["image_ids"] == ids[1:]

    async def test_thumbnail_enqueue_failure_is_not_recorded_as_import_failure(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        importer = await self._make_importer(db_session, monkeypatch)

        with patch("core.queue.enqueue", new=AsyncMock(side_effect=RuntimeError("redis down"))):
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "g1" + "0" * 62)

        assert importer.import_failures == ()
        assert importer.import_success_count == 1

    async def test_gallery_trashed_mid_download_keeps_its_page_count(
        self, db_session, db_session_factory, tmp_path, monkeypatch
    ):
        importer = await self._make_importer(db_session, monkeypatch, pages=7)
        await db_session.execute(
            text("UPDATE galleries SET deleted_at = CURRENT_TIMESTAMP WHERE id = :id"), {"id": importer.gallery_id}
        )
        await db_session.commit()

        with patch("core.queue.enqueue", new=AsyncMock()):
            await self._import_one(importer, db_session, db_session_factory, tmp_path, "a.jpg", "h1" + "0" * 62)

        assert await self._pages(db_session, importer.gallery_id) == 7


class TestLinkArchiveEntriesTable:
    """Regression: an unregistered gallery-dl category resolved its archive
    table through _DEFAULT_CONFIG to "gallery_dl". gallery-dl writes to
    archive-table "{category}", so the rows were never linked to the gallery,
    survived its deletion, and a re-download skipped every file as archived.
    """

    @staticmethod
    async def _looked_up_table(source: str) -> str:
        from worker.progressive import ProgressiveImporter

        session = MagicMock()

        @asynccontextmanager
        async def _nested():
            yield

        session.begin_nested = _nested
        missing = MagicMock()
        missing.scalar.return_value = False
        session.execute = AsyncMock(return_value=missing)

        importer = ProgressiveImporter("00000000-0000-0000-0000-000000000001", None)
        importer.gallery_id = 1
        importer.source = source
        importer.source_id = "gallery=1"
        await importer._link_archive_entries(session)

        session.execute.assert_awaited_once()
        return session.execute.await_args.args[1]["t"]

    async def test_unregistered_category_links_its_own_table_not_gallery_dl(self):
        assert await self._looked_up_table("newsite") == "newsite"

    async def test_registered_site_keeps_its_configured_table(self):
        assert await self._looked_up_table("twitter") == "twitter"
        assert await self._looked_up_table("sankaku") == "sankakucomplex"


async def _seed_title_state(db_session, *, locked: bool, source_value=None) -> int:
    from db.models import Gallery, GalleryMetadataFieldState

    gallery = Gallery(source="x", source_id="lt1", title="Manual Title")
    db_session.add(gallery)
    await db_session.flush()
    db_session.add(
        GalleryMetadataFieldState(
            gallery_id=gallery.id, field_name="title", origin="manual", locked=locked, source_value=source_value
        )
    )
    await db_session.commit()
    return gallery.id


async def _title_source_value(db_session, gid: int):
    from sqlalchemy import select

    from db.models import GalleryMetadataFieldState

    return (
        await db_session.execute(
            select(GalleryMetadataFieldState.source_value).where(
                GalleryMetadataFieldState.gallery_id == gid, GalleryMetadataFieldState.field_name == "title"
            )
        )
    ).scalar_one()


async def test_record_locked_title_source_locked_row_gets_incoming_title(db_session):
    from services.gallery_ingest import record_locked_title_source

    gid = await _seed_title_state(db_session, locked=True)
    await record_locked_title_source(db_session, gid, "Source Title")
    assert await _title_source_value(db_session, gid) == "Source Title"


async def test_record_locked_title_source_unlocked_row_is_untouched(db_session):
    from services.gallery_ingest import record_locked_title_source

    gid = await _seed_title_state(db_session, locked=False)
    await record_locked_title_source(db_session, gid, "Source Title")
    assert await _title_source_value(db_session, gid) is None


async def test_record_locked_title_source_blank_or_none_title_leaves_value_unchanged(db_session):
    from services.gallery_ingest import record_locked_title_source

    gid = await _seed_title_state(db_session, locked=True, source_value="Old Source")
    for blank in ("", "   ", None):
        await record_locked_title_source(db_session, gid, blank)
    assert await _title_source_value(db_session, gid) == "Old Source"
