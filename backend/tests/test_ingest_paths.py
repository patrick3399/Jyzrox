"""Characterization of the three ingest paths: batch import (``import_job``),
folder import (``local_import_job``) and ``ProgressiveImporter``.

Each test runs on SQLite and, when a server is given, on real PostgreSQL with
``db/init.sql`` (NOT NULL, constraints and triggers are invisible to SQLite):

    JYZROX_TEST_PG_DSN=postgresql://postgres:x@127.0.0.1:55439/postgres \
        .venv/bin/pytest tests/test_ingest_paths.py
"""

import asyncio
import hashlib
import json
import os
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event, select, text

from db.models import (
    Blob,
    DownloadJob,
    ExcludedBlob,
    Gallery,
    GalleryMetadataFieldState,
    Image,
    User,
)
from plugins.builtin.gallery_dl._identity import UrlIdentity
from plugins.models import GalleryImportData

_PG_DSN = os.environ.get("JYZROX_TEST_PG_DSN")
_INIT_SQL = Path(__file__).resolve().parent.parent.parent / "db" / "init.sql"
_EH_URL = "https://e-hentai.org/g/3565356/abcdef1234/"


@pytest.fixture(params=["sqlite", "postgres"])
async def db(request, db_engine, db_session_factory):
    """Session factory on either backend."""
    if request.param == "sqlite":
        engine, factory = db_engine, db_session_factory

        def functions(dbapi_conn, _rec):
            dbapi_conn.create_function("cardinality", 1, lambda v: None if v is None else len(json.loads(v)))

        # The shared-cache database lives as long as one connection is open; the
        # others are replaced so they get the function registered.
        async with engine.connect() as keeper:
            event.listen(engine.sync_engine, "connect", functions)
            for stmt in (
                "CREATE UNIQUE INDEX IF NOT EXISTS t_gallery_key ON galleries (source, source_id)",
                "CREATE UNIQUE INDEX IF NOT EXISTS t_image_page ON images (gallery_id, page_num)",
            ):
                await keeper.execute(text(stmt))
            await keeper.commit()
            raw = await keeper.get_raw_connection()
            await raw.driver_connection.create_function("cardinality", 1, lambda v: len(json.loads(v)) if v else None)
            key = (list, sqlite3.PrepareProtocol)
            previous = sqlite3.adapters.get(key)
            sqlite3.register_adapter(list, json.dumps)
            try:
                yield factory
            finally:
                if previous is None:
                    sqlite3.adapters.pop(key, None)
                else:
                    sqlite3.adapters[key] = previous
        return

    if not _PG_DSN:
        pytest.skip("JYZROX_TEST_PG_DSN is not set")
    import asyncpg
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    name = f"jyzrox_ingest_test_{uuid.uuid4().hex[:12]}"
    admin = await asyncpg.connect(_PG_DSN)
    await admin.execute(f'CREATE DATABASE "{name}"')
    dsn = f"{_PG_DSN.rsplit('/', 1)[0]}/{name}"
    engine = None
    try:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_INIT_SQL.read_text(encoding="utf-8"))
        finally:
            await conn.close()
        engine = create_async_engine(dsn.replace("postgresql://", "postgresql+asyncpg://", 1))
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        if engine is not None:
            await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


@pytest.fixture(autouse=True)
def _side_effects(db):
    with (
        patch("worker.importer.AsyncSessionLocal", db),
        patch("worker.progressive.AsyncSessionLocal", db),
        patch("core.events.emit_safe", AsyncMock()),
        patch("worker.progressive.emit_safe", AsyncMock()),
        patch("services.gallery_lifecycle.invalidate_sources_cache", AsyncMock()),
        patch("core.queue.enqueue", AsyncMock()),
    ):
        yield


@pytest.fixture
def redis():
    r = AsyncMock()
    r.get = AsyncMock(return_value=None)
    return r


# ── helpers ──────────────────────────────────────────────────────────────


def _payload(tag: str) -> bytes:
    return b"\xff\xd8\xff\xe0" + tag.encode() + b"\x00" * 32


def _sha(tag: str) -> str:
    return hashlib.sha256(_payload(tag)).hexdigest()


def _unique() -> str:
    """Content no earlier test has stored in the shared CAS directory."""
    return uuid.uuid4().hex[:8]


def _files(folder: Path, *tags: str) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for number, tag in enumerate(tags, start=1):
        path = folder / f"{number:03d}.jpg"
        path.write_bytes(_payload(tag))
        paths.append(path)
    return paths


def _metadata(folder: Path, **meta) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "metadata.json").write_text(json.dumps(meta))


async def _seed(db, *objects) -> None:
    async with db() as session:
        session.add_all(objects)
        await session.commit()


async def _stored(db, **values) -> int:
    """A gallery that already holds every metadata field."""
    row = {
        "source": "ehentai",
        "source_id": "42",
        "title": "Old title",
        "title_jpn": "旧題",
        "category": "doujinshi",
        "language": "japanese",
        "pages": 0,
        "source_pages": 9,
        "posted_at": datetime(2020, 1, 2, tzinfo=UTC),
        "uploader": "old-uploader",
        "download_status": "complete",
        "tags_array": [],
        "artist_id": "ehentai:old",
        "source_url": "https://old.example/g/42/",
    }
    row.update(values)
    gallery = Gallery(**row)
    await _seed(db, gallery)
    return gallery.id


async def _gallery(db, gallery_id: int) -> dict:
    async with db() as session:
        g = await session.get(Gallery, gallery_id)
        return {
            "source": g.source,
            "source_id": g.source_id,
            "title": g.title,
            "title_jpn": g.title_jpn,
            "category": g.category,
            "language": g.language,
            "pages": g.pages,
            "source_pages": g.source_pages,
            "posted_at": g.posted_at.date().isoformat() if g.posted_at else None,
            "uploader": g.uploader,
            "download_status": g.download_status,
            "tags": sorted(g.tags_array or []),
            "artist_id": g.artist_id,
            "source_url": g.source_url,
        }


async def _images(db, gallery_id: int) -> list[tuple]:
    async with db() as session:
        rows = await session.execute(
            select(Image.page_num, Image.filename, Image.blob_sha256, Image.visibility)
            .where(Image.gallery_id == gallery_id)
            .order_by(Image.page_num)
        )
        return [tuple(r) for r in rows]


async def _refs(db, *tags: str) -> list[int | None]:
    async with db() as session:
        out = []
        for tag in tags:
            blob = await session.get(Blob, _sha(tag))
            out.append(blob.ref_count if blob else None)
        return out


async def _image(db, gallery_id: int, page: int, tag: str, visibility: str = "active") -> None:
    async with db() as session:
        if await session.get(Blob, _sha(tag)) is None:
            session.add(Blob(sha256=_sha(tag), file_size=36, extension=".jpg", ref_count=1))
            await session.flush()
        session.add(
            Image(
                gallery_id=gallery_id,
                page_num=page,
                filename=f"old{page}.jpg",
                blob_sha256=_sha(tag),
                visibility=visibility,
            )
        )
        await session.commit()


async def _import(folder: Path, **kwargs) -> dict:
    from worker.importer import import_job

    return await import_job({}, str(folder), **kwargs)


async def _local(redis, folder: Path, gallery_id: int) -> dict:
    from worker.importer import local_import_job

    return await local_import_job({"redis": redis}, str(folder), "copy", gallery_id)


def _progressive(job_id=None, user_id=None, url=None):
    from worker.progressive import ProgressiveImporter

    importer = ProgressiveImporter(job_id, user_id)
    importer.source_url = url
    return importer


def _data(**values) -> GalleryImportData:
    row = {
        "source": "ehentai",
        "source_id": "42",
        "title": "New title",
        "title_jpn": "新題",
        "category": "manga",
        "language": "english",
        "tags": ["artist:someone"],
        "artist_id": "ehentai:someone",
        "page_count": 3,
        "posted_at": datetime(2021, 3, 4, tzinfo=UTC),
        "uploader": "new-uploader",
    }
    row.update(values)
    return GalleryImportData(**row)


_BLANK = {
    "title": "",
    "title_jpn": "",
    "category": "",
    "language": "",
    "tags": [],
    "artist_id": None,
    "page_count": 0,
    "posted_at": None,
    "uploader": "",
}

_FULL_META = {
    "category": "exhentai",
    "gallery_id": 42,
    "title": "New title",
    "title_jpn": "新題",
    "gallery_category": "manga",
    "lang": "english",
    "uploader": "new-uploader",
    "date": "2021-03-04 00:00:00",
    "tags": ["artist:someone"],
}


# ── batch import ─────────────────────────────────────────────────────────


async def test_batch_new_gallery_writes_every_metadata_field(db, tmp_path):
    user = User(username=_unique(), password_hash="x")
    await _seed(db, user)
    a, b = _unique(), _unique()
    folder = tmp_path / "dl"
    _files(folder, a, b)
    _metadata(folder, **_FULL_META)

    result = await _import(folder, user_id=user.id, source_url=_EH_URL)

    assert result == {"status": "done", "gallery_id": result["gallery_id"], "pages": 2, "import_failures": []}
    assert await _gallery(db, result["gallery_id"]) == {
        "source": "ehentai",
        "source_id": "42",
        "title": "New title",
        "title_jpn": "新題",
        "category": "manga",
        "language": "english",
        "pages": 2,
        "source_pages": None,
        "posted_at": "2021-03-04",
        "uploader": "new-uploader",
        "download_status": "complete",
        "tags": ["artist:someone"],
        "artist_id": "ehentai:someone",
        "source_url": _EH_URL,
    }
    assert await _images(db, result["gallery_id"]) == [
        (1, "001.jpg", _sha(a), "active"),
        (2, "002.jpg", _sha(b), "active"),
    ]
    assert await _refs(db, a, b) == [1, 1]
    assert not folder.exists()
    async with db() as session:
        assert (await session.get(Gallery, result["gallery_id"])).created_by_user_id == user.id


async def test_batch_existing_gallery_with_full_metadata(db, tmp_path):
    gallery_id = await _stored(db)
    folder = tmp_path / "dl"
    _files(folder, _unique())
    _metadata(folder, **_FULL_META)

    await _import(folder, source_url=_EH_URL)

    row = await _gallery(db, gallery_id)
    assert row == {
        "source": "ehentai",
        "source_id": "42",
        "title": "New title",
        "title_jpn": "旧題",
        "category": "doujinshi",
        "language": "japanese",
        "pages": 1,
        "source_pages": 9,
        "posted_at": "2020-01-02",
        "uploader": "old-uploader",
        "download_status": "complete",
        "tags": ["artist:someone"],
        "artist_id": "ehentai:someone",
        "source_url": _EH_URL,
    }


async def test_batch_existing_gallery_blank_title_and_artist_keep_stored(db, tmp_path):
    gallery_id = await _stored(db)
    folder = tmp_path / "dl" / "42"
    _files(folder, _unique())
    _metadata(folder, category="exhentai", gallery_id=42)

    await _import(folder, source_url=_EH_URL)

    row = await _gallery(db, gallery_id)
    assert (row["artist_id"], row["title_jpn"], row["uploader"]) == ("ehentai:old", "旧題", "old-uploader")


async def test_batch_reimport_keeps_tags_already_on_the_gallery_when_metadata_has_none(db, tmp_path):
    folder = tmp_path / "dl"
    _files(folder, _unique())
    _metadata(folder, **_FULL_META)
    gallery_id = (await _import(folder, source_url=_EH_URL))["gallery_id"]

    _files(folder, _unique())
    _metadata(folder, category="exhentai", gallery_id=42)
    await _import(folder, source_url=_EH_URL)

    assert (await _gallery(db, gallery_id))["tags"] == ["artist:someone"]


async def test_batch_reimport_without_source_url_keeps_stored_source_url(db, tmp_path):
    gallery_id = await _stored(db)
    folder = tmp_path / "dl"
    _files(folder, _unique())
    _metadata(folder, **_FULL_META)

    await _import(folder)

    assert (await _gallery(db, gallery_id))["source_url"] == "https://old.example/g/42/"


async def test_batch_conflicting_page_is_not_inserted_and_takes_no_ref(db, tmp_path):
    old, new = _unique(), _unique()
    gallery_id = await _stored(db)
    await _image(db, gallery_id, 1, old)
    folder = tmp_path / "dl"
    _files(folder, new)
    _metadata(folder, **_FULL_META)

    result = await _import(folder, source_url=_EH_URL)

    assert result["pages"] == 1
    assert await _images(db, gallery_id) == [(1, "old1.jpg", _sha(old), "active")]
    assert await _refs(db, old, new) == [1, 0]


async def test_batch_excluded_blob_and_hidden_page(db, tmp_path):
    hidden, excluded, kept = _unique(), _unique(), _unique()
    gallery_id = await _stored(db)
    await _image(db, gallery_id, 7, hidden, "user_hidden")
    await _seed(db, ExcludedBlob(gallery_id=gallery_id, blob_sha256=_sha(excluded)))
    folder = tmp_path / "dl"
    _files(folder, excluded, kept)
    _metadata(folder, **_FULL_META)

    result = await _import(folder, source_url=_EH_URL)

    assert result["pages"] == 1
    assert [(r[0], r[2]) for r in await _images(db, gallery_id)] == [(1, _sha(kept)), (7, _sha(hidden))]
    assert await _refs(db, excluded, kept) == [None, 1]


async def test_batch_locked_title_is_kept_and_source_value_recorded(db, tmp_path):
    gallery_id = await _stored(db)
    await _seed(db, GalleryMetadataFieldState(gallery_id=gallery_id, field_name="title", origin="manual", locked=True))
    folder = tmp_path / "dl"
    _files(folder, _unique())
    _metadata(folder, **_FULL_META)

    await _import(folder, source_url=_EH_URL)

    assert (await _gallery(db, gallery_id))["title"] == "Old title"
    async with db() as session:
        state = await session.get(GalleryMetadataFieldState, (gallery_id, "title"))
        assert state.source_value == "New title"


async def test_batch_trashed_gallery_is_left_alone(db, tmp_path):
    gallery_id = await _stored(db, deleted_at=datetime.now(UTC))
    before = await _gallery(db, gallery_id)
    folder = tmp_path / "dl"
    _files(folder, _unique())
    _metadata(folder, **_FULL_META)

    result = await _import(folder, source_url=_EH_URL)

    assert result == {"status": "skipped_trashed", "source": "ehentai", "source_id": "42"}
    assert await _gallery(db, gallery_id) == before
    assert await _images(db, gallery_id) == []
    assert folder.exists()


@pytest.mark.parametrize(("failing", "status"), [(0, "complete"), (1, "partial"), (2, "failed")])
async def test_batch_terminal_status(db, tmp_path, failing, status):
    from worker.helpers import _sha256

    folder = tmp_path / "dl"
    files = _files(folder, _unique(), _unique())
    _metadata(folder, **_FULL_META)
    broken = set(files[:failing])

    def sha(path):
        if path in broken:
            raise OSError("gone")
        return _sha256(path)

    with patch("worker.importer._sha256", side_effect=sha):
        result = await _import(folder, source_url=_EH_URL)

    assert result["status"] == ("done" if status == "complete" else status)
    assert (await _gallery(db, result["gallery_id"]))["download_status"] == status
    assert folder.exists() == bool(failing)


async def test_batch_does_not_link_the_download_job(db, tmp_path):
    job_id = uuid.uuid4()
    await _seed(db, DownloadJob(id=job_id, url=_EH_URL, status="running"))
    folder = tmp_path / "dl"
    _files(folder, _unique())
    _metadata(folder, **_FULL_META)

    await _import(folder, db_job_id=str(job_id), source_url=_EH_URL)

    async with db() as session:
        assert (await session.get(DownloadJob, job_id)).gallery_id is None


# ── folder import ────────────────────────────────────────────────────────


async def _local_gallery(db, **values) -> int:
    return await _stored(db, source="local", source_id=_unique(), download_status="importing", **values)


async def test_local_import_touches_only_pages_and_status(db, tmp_path, redis):
    gallery_id = await _local_gallery(db)
    before = await _gallery(db, gallery_id)
    a, b = _unique(), _unique()
    _files(tmp_path / "src", a, b)

    result = await _local(redis, tmp_path / "src", gallery_id)

    assert result == {"status": "done", "processed": 2, "import_failures": []}
    assert await _gallery(db, gallery_id) == before | {"pages": 2, "download_status": "complete"}
    assert await _images(db, gallery_id) == [(1, "001.jpg", _sha(a), "active"), (2, "002.jpg", _sha(b), "active")]
    assert await _refs(db, a, b) == [1, 1]


async def test_local_import_skips_excluded_and_known_content(db, tmp_path, redis):
    known, excluded, new = _unique(), _unique(), _unique()
    gallery_id = await _local_gallery(db)
    await _image(db, gallery_id, 1, known)
    await _seed(db, ExcludedBlob(gallery_id=gallery_id, blob_sha256=_sha(excluded)))
    _files(tmp_path / "src", known, excluded, new)

    result = await _local(redis, tmp_path / "src", gallery_id)

    assert result["processed"] == 1
    assert [(r[0], r[2]) for r in await _images(db, gallery_id)] == [(1, _sha(known)), (2, _sha(new))]
    assert await _refs(db, known, excluded, new) == [1, None, 1]


async def test_local_import_same_content_twice_takes_one_ref(db, tmp_path, redis):
    tag = _unique()
    gallery_id = await _local_gallery(db)
    _files(tmp_path / "src", tag, tag)

    await _local(redis, tmp_path / "src", gallery_id)

    assert len(await _images(db, gallery_id)) == 1
    assert await _refs(db, tag) == [1]


async def test_local_import_replay_with_hidden_and_replaced_images_counts_only_active_pages(db, tmp_path, redis):
    gallery_id = await _local_gallery(db)
    await _image(db, gallery_id, 1, _unique(), "user_hidden")
    await _image(db, gallery_id, 2, _unique(), "replaced")
    _files(tmp_path / "src", _unique())

    await _local(redis, tmp_path / "src", gallery_id)

    assert (await _gallery(db, gallery_id))["pages"] == 1


async def test_local_import_trashed_gallery_is_left_alone(db, tmp_path, redis):
    gallery_id = await _local_gallery(db, deleted_at=datetime.now(UTC))
    before = await _gallery(db, gallery_id)
    _files(tmp_path / "src", _unique())

    result = await _local(redis, tmp_path / "src", gallery_id)

    assert result == {"status": "skipped_trashed", "gallery_id": gallery_id}
    assert await _gallery(db, gallery_id) == before
    assert await _images(db, gallery_id) == []


@pytest.mark.parametrize(("failing", "status"), [(0, "complete"), (1, "partial"), (2, "failed")])
async def test_local_import_terminal_status(db, tmp_path, redis, failing, status):
    from services.source_identity import hash_file_with_identity

    gallery_id = await _local_gallery(db)
    files = _files(tmp_path / "src", _unique(), _unique())
    broken = set(files[:failing])

    def sha(path):
        if path in broken:
            raise OSError("gone")
        return hash_file_with_identity(path)

    with patch("worker.importer.hash_file_with_identity", side_effect=sha):
        result = await _local(redis, tmp_path / "src", gallery_id)

    assert result["status"] == ("done" if status == "complete" else status)
    assert (await _gallery(db, gallery_id))["download_status"] == status


async def test_local_import_crash_with_hidden_image_counts_only_active_pages_and_marks_partial(db, tmp_path, redis):
    gallery_id = await _local_gallery(db)
    await _image(db, gallery_id, 1, _unique(), "user_hidden")
    await _image(db, gallery_id, 2, _unique())
    _files(tmp_path / "src", _unique())

    with (
        patch("worker.importer.store_blob", AsyncMock(side_effect=RuntimeError("boom"))),
        pytest.raises(RuntimeError),
    ):
        await _local(redis, tmp_path / "src", gallery_id)

    row = await _gallery(db, gallery_id)
    assert (row["pages"], row["download_status"]) == (1, "partial")


# ── progressive ──────────────────────────────────────────────────────────


async def _job(db) -> uuid.UUID:
    job_id = uuid.uuid4()
    await _seed(db, DownloadJob(id=job_id, url=_EH_URL, status="running"))
    return job_id


async def _linked(db, job_id: uuid.UUID) -> int | None:
    async with db() as session:
        return (await session.get(DownloadJob, job_id)).gallery_id


async def test_progressive_new_gallery_from_import_data(db, tmp_path):
    job_id = await _job(db)
    importer = _progressive(str(job_id), url=_EH_URL)

    gallery_id = await importer.ensure_gallery_from_import_data(_data())

    assert await _gallery(db, gallery_id) == {
        "source": "ehentai",
        "source_id": "42",
        "title": "New title",
        "title_jpn": "新題",
        "category": "manga",
        "language": "english",
        "pages": 0,
        "source_pages": 3,
        "posted_at": "2021-03-04",
        "uploader": "new-uploader",
        "download_status": "downloading",
        "tags": ["artist:someone"],
        "artist_id": "ehentai:someone",
        "source_url": _EH_URL,
    }
    assert await _linked(db, job_id) == gallery_id


@pytest.mark.parametrize("blank", [False, True])
async def test_progressive_existing_gallery_from_import_data(db, tmp_path, blank):
    stored_id = await _stored(db, tags_array=["general:old"])
    before = await _gallery(db, stored_id)
    importer = _progressive(url=None if blank else _EH_URL)

    gallery_id = await importer.ensure_gallery_from_import_data(_data(**_BLANK) if blank else _data())

    assert gallery_id == stored_id
    changed = {"download_status": "downloading"}
    if not blank:
        changed |= {
            "title": "New title",
            "source_pages": 3,
            "tags": ["artist:someone"],
            "artist_id": "ehentai:someone",
        }
    assert await _gallery(db, gallery_id) == before | changed


async def test_progressive_from_metadata_new_gallery(db, tmp_path):
    job_id = await _job(db)
    importer = _progressive(str(job_id), url=_EH_URL)

    gallery_id = await importer.ensure_gallery(_FULL_META, tmp_path)

    row = await _gallery(db, gallery_id)
    assert (row["title"], row["artist_id"], row["source_url"]) == ("New title", "ehentai:someone", _EH_URL)
    assert await _linked(db, job_id) == gallery_id


async def test_progressive_from_identity_work_and_account(db, tmp_path):
    job_id = await _job(db)
    work = _progressive(str(job_id), url=_EH_URL)
    work_id = await work.ensure_gallery_from_identity(
        UrlIdentity("ehentai", "gallery=1", False, "exhentai"), _FULL_META, tmp_path
    )
    account = _progressive(url="https://x.com/foo/media")
    account_id = await account.ensure_gallery_from_identity(
        UrlIdentity("twitter", "foo", True, "twitter"), None, tmp_path
    )

    row = await _gallery(db, work_id)
    assert (row["title"], row["uploader"], row["tags"], row["artist_id"]) == (
        "New title",
        "new-uploader",
        ["artist:someone"],
        "ehentai:someone",
    )
    assert await _linked(db, job_id) == work_id
    row = await _gallery(db, account_id)
    assert (row["title"], row["uploader"], row["artist_id"]) == ("foo", "", "twitter:foo")


@pytest.mark.parametrize(
    ("url", "source_id", "artist_id"),
    [(_EH_URL, "3565356", None), ("https://x.com/foo/media", "foo", "twitter:foo")],
)
async def test_progressive_from_url_only_account_url_makes_gallery_its_own_artist(
    db, tmp_path, url, source_id, artist_id
):
    job_id = await _job(db)
    importer = _progressive(str(job_id), url=url)

    # gallery-dl is not installed here, so its URL matcher is stubbed.
    identity = UrlIdentity("twitter", "foo", True, "twitter") if artist_id else None
    with patch("plugins.builtin.gallery_dl._identity.resolve_url_identity", return_value=identity):
        gallery_id = await importer.ensure_gallery_from_url(url, tmp_path)

    row = await _gallery(db, gallery_id)
    assert (row["source_id"], row["title"], row["artist_id"]) == (source_id, source_id, artist_id)
    assert await _linked(db, job_id) == gallery_id


async def test_progressive_from_url_keeps_stored_metadata(db, tmp_path):
    stored_id = await _stored(db, source_id="3565356")
    before = await _gallery(db, stored_id)

    gallery_id = await _progressive(url=_EH_URL).ensure_gallery_from_url(_EH_URL, tmp_path)

    assert gallery_id == stored_id
    assert await _gallery(db, gallery_id) == before | {"download_status": "downloading"}


async def test_progressive_locked_title_is_kept_and_source_value_recorded(db, tmp_path):
    gallery_id = await _stored(db)
    await _seed(db, GalleryMetadataFieldState(gallery_id=gallery_id, field_name="title", origin="manual", locked=True))

    await _progressive(url=_EH_URL).ensure_gallery_from_import_data(_data())

    assert (await _gallery(db, gallery_id))["title"] == "Old title"
    async with db() as session:
        state = await session.get(GalleryMetadataFieldState, (gallery_id, "title"))
        assert state.source_value == "New title"


async def test_progressive_trashed_gallery_is_left_alone(db, tmp_path):
    gallery_id = await _stored(db, deleted_at=datetime.now(UTC))
    before = await _gallery(db, gallery_id)
    job_id = await _job(db)
    importer = _progressive(str(job_id), url=_EH_URL)
    file = _files(tmp_path / "staging", _unique())[0]

    assert await importer.ensure_gallery_from_import_data(_data()) == gallery_id
    await importer.import_file(file)
    assert await importer.finalize(tmp_path / "staging") is None

    assert await _gallery(db, gallery_id) == before
    assert await _images(db, gallery_id) == []
    assert await _linked(db, job_id) is None


async def test_progressive_import_refs_exclusions_and_page_count(db, tmp_path):
    hidden, excluded, new, clash = _unique(), _unique(), _unique(), _unique()
    gallery_id = await _stored(db)
    await _image(db, gallery_id, 1, hidden, "user_hidden")
    await _seed(db, ExcludedBlob(gallery_id=gallery_id, blob_sha256=_sha(excluded)))
    importer = _progressive(url=_EH_URL)
    await importer.ensure_gallery_from_import_data(_data())
    files = _files(tmp_path / "staging", new, excluded, new)

    for file in files:
        await importer.import_file(file)
    await asyncio.gather(*importer._tasks)
    # A page number already taken: the insert conflicts and takes no reference.
    late = _files(tmp_path / "late", clash)[0].rename(tmp_path / "late" / "009.jpg")
    importer._page_counter = 0
    await importer.import_file(late)
    await importer.finalize(tmp_path / "staging")

    assert [(r[0], r[2]) for r in await _images(db, gallery_id)] == [(1, _sha(hidden)), (2, _sha(new))]
    assert await _refs(db, excluded, new, clash) == [None, 1, 0]
    row = await _gallery(db, gallery_id)
    assert (row["pages"], row["download_status"]) == (1, "complete")


@pytest.mark.parametrize(
    ("failing", "partial", "status"),
    [
        (0, False, "complete"),
        (0, True, "partial"),
        (1, False, "partial"),
        (2, False, "failed"),
        (2, True, "failed"),
    ],
)
async def test_progressive_terminal_status(db, tmp_path, failing, partial, status):
    from services.cas import store_blob

    importer = _progressive(url=_EH_URL)
    gallery_id = await importer.ensure_gallery_from_import_data(_data())
    files = _files(tmp_path / "staging", _unique(), _unique())
    broken = set(files[:failing])

    async def store(path, sha256, session):
        if path in broken:
            raise OSError("disk")
        return await store_blob(path, sha256, session)

    with patch("worker.progressive.store_blob", side_effect=store):
        for file in files:
            await importer.import_file(file)
        await importer.finalize(tmp_path / "staging", partial=partial)

    assert importer.download_status == status
    assert (await _gallery(db, gallery_id))["download_status"] == status


async def test_progressive_abort_counts_active_pages(db, tmp_path):
    importer = _progressive(url=_EH_URL)
    gallery_id = await importer.ensure_gallery_from_import_data(_data())
    await _image(db, gallery_id, 5, _unique(), "user_hidden")
    await importer.import_file(_files(tmp_path / "staging", _unique())[0])
    await asyncio.gather(*importer._tasks)

    await importer.abort()

    row = await _gallery(db, gallery_id)
    assert (row["pages"], row["download_status"]) == (1, "partial")
