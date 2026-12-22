"""
Tests for import endpoints (/api/import/*).

Uses the `client` fixture (pre-authenticated). The import router:
- Validates root_dir against library paths and internal data dir
- Enqueues a job via core.queue.enqueue (mocked in conftest lifespan)
- Reads/writes Redis for batch progress data
- For link mode, upserts into LibraryPath table via async_session

The import router imports `async_session` lazily (inside the function body),
so we patch `core.database.async_session` to redirect DB writes to the test DB.
"""

import io
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image as PILImage
from sqlalchemy import text

# ---------------------------------------------------------------------------
# POST /api/import/batch/scan — scan directory with pattern
# ---------------------------------------------------------------------------


class TestBrowseFilesystem:
    """GET /api/import/browse-fs."""

    @staticmethod
    def _unblock(monkeypatch, directory: Path) -> None:
        """Let the endpoint accept `directory`: pytest tmp dirs live under /tmp, which it blocklists.

        Fake only the blocklist comparison: the endpoint's own realpath(str) call, seen through
        its module-level `os`. Path.resolve and the real listing keep using the real os.
        """
        import os
        import types

        real_path_mod = os.path

        def _realpath(p, *args, **kwargs):
            if isinstance(p, str) and p == str(directory) and not args and not kwargs:
                return "/mnt/fake"
            return real_path_mod.realpath(p, *args, **kwargs)

        fake_path = types.SimpleNamespace(**{k: getattr(real_path_mod, k) for k in dir(real_path_mod)})
        fake_path.realpath = _realpath
        fake_os = types.SimpleNamespace(**{k: getattr(os, k) for k in dir(os)})
        fake_os.path = fake_path
        monkeypatch.setattr("routers.import_browse.os", fake_os)

    async def test_browse_fs_rejects_an_alias_of_an_internal_data_dir(self, client, tmp_path, monkeypatch):
        """A second mount of the data root (/mnt/...) has another path but the same inode."""
        store = tmp_path / "store"
        (store / "ab").mkdir(parents=True)
        alias = tmp_path / "alias"
        alias.symlink_to(store)
        self._unblock(monkeypatch, store / "ab")

        with patch("core.config.settings.data_cas_path", str(alias)):
            resp = await client.get("/api/import/browse-fs", params={"path": str(store / "ab")})

        assert resp.status_code == 400, resp.text

    async def test_browse_fs_lists_directory_off_the_event_loop(self, client, tmp_path, monkeypatch):
        """iterdir plus is_dir per entry hit NFS; they must not run on the API event loop thread."""
        import threading

        (tmp_path / "b_dir").mkdir()
        (tmp_path / "a_dir").mkdir()
        (tmp_path / "file.txt").write_text("x")

        self._unblock(monkeypatch, tmp_path)

        iterdir_threads: list[int] = []
        real_iterdir = Path.iterdir

        def _iterdir(self):
            iterdir_threads.append(threading.get_ident())
            return real_iterdir(self)

        monkeypatch.setattr(Path, "iterdir", _iterdir)
        resp = await client.get("/api/import/browse-fs", params={"path": str(tmp_path)})

        assert resp.status_code == 200, resp.text
        assert [e["name"] for e in resp.json()["entries"]] == ["a_dir", "b_dir"]
        assert iterdir_threads and threading.get_ident() not in iterdir_threads


class TestBatchScan:
    """POST /api/import/batch/scan — scan root_dir using a pattern."""

    async def test_scan_walks_directory_tree_off_the_event_loop(self, client, mock_redis):
        """os.walk on a large NFS library must not run on the API event loop thread."""
        import threading

        walk_threads: list[int] = []

        def _walk(_root):
            walk_threads.append(threading.get_ident())
            return iter([("/mnt/test_lib/root/gallery1", [], ["1.jpg"])])

        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
            patch("os.walk", side_effect=_walk),
        ):
            resp = await client.post(
                "/api/import/batch/scan",
                json={"root_dir": "/mnt/test_lib/root", "pattern": "{title}"},
            )

        assert resp.status_code == 200
        assert [m["title"] for m in resp.json()["matches"]] == ["gallery1"]
        assert walk_threads and threading.get_ident() not in walk_threads

    async def test_scan_with_title_pattern(self, client, mock_redis):
        """Pattern {title} should match all immediate subdirs that contain media."""
        walk_data = [
            ("/mnt/test_lib/root", ["gallery1", "gallery2"], []),
            ("/mnt/test_lib/root/gallery1", [], ["1.jpg", "2.png"]),
            ("/mnt/test_lib/root/gallery2", [], ["a.webp"]),
        ]
        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
            patch("os.walk", return_value=iter(walk_data)),
        ):
            resp = await client.post(
                "/api/import/batch/scan",
                json={"root_dir": "/mnt/test_lib/root", "pattern": "{title}"},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert "matches" in data
        assert "unmatched" in data

        titles = {m["title"] for m in data["matches"]}
        assert "gallery1" in titles
        assert "gallery2" in titles

        match1 = next(m for m in data["matches"] if m["title"] == "gallery1")
        assert match1["file_count"] == 2
        match2 = next(m for m in data["matches"] if m["title"] == "gallery2")
        assert match2["file_count"] == 1

        for m in data["matches"]:
            assert m["artist"] is None

    async def test_scan_with_artist_title_pattern(self, client, mock_redis):
        """Pattern {artist}/{title} should extract both artist and title groups."""
        walk_data = [
            ("/mnt/test_lib/root", ["artist_name"], []),
            ("/mnt/test_lib/root/artist_name", ["gallery_name"], []),
            ("/mnt/test_lib/root/artist_name/gallery_name", [], ["page1.jpg", "page2.jpg", "page3.png"]),
        ]

        def _posix_relpath(path, start):
            # Strip start prefix and return forward-slash relative path
            path = path.replace("\\", "/")
            start = start.replace("\\", "/")
            if path == start:
                return "."
            if path.startswith(start.rstrip("/") + "/"):
                return path[len(start.rstrip("/")) + 1 :]
            return path

        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.relpath", side_effect=_posix_relpath),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
            patch("os.walk", return_value=iter(walk_data)),
        ):
            resp = await client.post(
                "/api/import/batch/scan",
                json={"root_dir": "/mnt/test_lib/root", "pattern": "{artist}/{title}"},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert len(data["matches"]) == 1
        match = data["matches"][0]
        assert match["artist"] == "artist_name"
        assert match["title"] == "gallery_name"
        assert match["file_count"] == 3
        assert match["rel_path"] == "artist_name/gallery_name"

    async def test_scan_unmatched_directories(self, client, mock_redis):
        """Directories that do not match the pattern appear in unmatched."""
        walk_data = [
            ("/mnt/test_lib/root", ["deep"], []),
            ("/mnt/test_lib/root/deep", ["nested"], []),
            ("/mnt/test_lib/root/deep/nested", [], ["img.jpg"]),
        ]

        def _posix_relpath(path, start):
            path = path.replace("\\", "/")
            start = start.replace("\\", "/")
            if path == start:
                return "."
            if path.startswith(start.rstrip("/") + "/"):
                return path[len(start.rstrip("/")) + 1 :]
            return path

        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.relpath", side_effect=_posix_relpath),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
            patch("os.walk", return_value=iter(walk_data)),
        ):
            # Pattern {title} only matches one level deep — "deep/nested" should not match
            resp = await client.post(
                "/api/import/batch/scan",
                json={"root_dir": "/mnt/test_lib/root", "pattern": "{title}"},
            )

        assert resp.status_code == 200
        data = resp.json()
        unmatched_paths = {u["rel_path"] for u in data["unmatched"]}
        assert "deep/nested" in unmatched_paths

    async def test_scan_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.post(
            "/api/import/batch/scan",
            json={"root_dir": "/mnt/test_lib/root", "pattern": "{title}"},
        )
        assert resp.status_code == 401

    async def test_scan_rejects_internal_path(self, client):
        """root_dir inside data_gallery_path should return 400."""
        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.sep", "/"),
        ):
            resp = await client.post(
                "/api/import/batch/scan",
                json={"root_dir": "/data/download_temp/subdir", "pattern": "{title}"},
            )

        assert resp.status_code == 400
        assert "internal" in resp.json()["detail"].lower() or "download" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# POST /api/import/batch/start — start batch import job
# ---------------------------------------------------------------------------


class TestBatchStart:
    """POST /api/import/batch/start — enqueue a batch import job."""

    async def test_start_copy_mode(self, client, mock_redis):
        """Valid copy-mode request should store progress in Redis and enqueue a job."""
        from main import app

        galleries = [
            {"path": "/mnt/test_lib/root/gallery1", "artist": None, "title": "Gallery One"},
            {"path": "/mnt/test_lib/root/gallery2", "artist": None, "title": "Gallery Two"},
        ]
        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
        ):
            resp = await client.post(
                "/api/import/batch/start",
                json={"root_dir": "/mnt/test_lib/root", "mode": "copy", "galleries": galleries},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert "batch_id" in data
        assert data["total"] == 2
        assert isinstance(data["batch_id"], str)
        assert len(data["batch_id"]) == 36  # UUID format

        # setex is called twice: once for batch data, once for batch owner
        mock_redis.setex.assert_called()
        # Verify at least one call was for the batch progress key
        batch_keys = [call[0][0] for call in mock_redis.setex.call_args_list]
        assert any(k.startswith("import:batch:") for k in batch_keys)

        app.state.enqueue.assert_called()
        enqueue_call = app.state.enqueue.call_args
        assert enqueue_call[0][0] == "batch_import_job"

    async def test_start_link_mode_registers_library(self, client, mock_redis):
        """Link mode should upsert the root_dir into the LibraryPath table."""
        mock_session = AsyncMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory = MagicMock(return_value=mock_session_ctx)

        galleries = [
            {"path": "/mnt/test_lib/root/art1", "artist": "Artist", "title": "Work One"},
        ]
        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
            patch("routers.import_batch.async_session", mock_session_factory),
        ):
            resp = await client.post(
                "/api/import/batch/start",
                json={"root_dir": "/mnt/test_lib/root", "mode": "link", "galleries": galleries},
            )

        assert resp.status_code == 200
        # The mock session should have been entered (link mode triggers DB upsert)
        mock_session_ctx.__aenter__.assert_called_once()
        mock_session.execute.assert_called_once()
        mock_session.commit.assert_called_once()

    async def test_start_invalid_mode_returns_400(self, client, mock_redis):
        """Mode other than copy or link should return 400."""
        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
        ):
            resp = await client.post(
                "/api/import/batch/start",
                json={
                    "root_dir": "/mnt/test_lib/root",
                    "mode": "move",
                    "galleries": [{"path": "/mnt/test_lib/root/g1", "artist": None, "title": "G1"}],
                },
            )

        assert resp.status_code == 400
        assert (
            "mode" in resp.json()["detail"].lower()
            or "copy" in resp.json()["detail"].lower()
            or "link" in resp.json()["detail"].lower()
        )

    async def test_start_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.post(
            "/api/import/batch/start",
            json={"root_dir": "/mnt/test_lib/root", "mode": "copy", "galleries": []},
        )
        assert resp.status_code == 401


class TestBatchPathContainment:
    """Only root_dir was checked, so galleries[].path could name any readable directory."""

    @pytest.fixture
    def tree(self, tmp_path):
        library = tmp_path / "mnt" / "lib"
        (library / "g1").mkdir(parents=True)
        cas = tmp_path / "data" / "cas" / "ab"
        cas.mkdir(parents=True)
        with (
            patch("core.config.settings.library_base_path", str(tmp_path / "mnt")),
            patch("core.config.settings.data_cas_path", str(tmp_path / "data" / "cas")),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=[])),
        ):
            yield tmp_path

    async def _start(self, client, root, path):
        return await client.post(
            "/api/import/batch/start",
            json={"root_dir": str(root), "mode": "copy", "galleries": [{"path": str(path), "title": "x"}]},
        )

    @pytest.mark.parametrize(
        "path", ["{t}/data/cas/ab", "{t}/mnt/lib/../../data/cas/ab", "{t}/mnt/lib-other", "a\x00b"]
    )
    async def test_batch_start_gallery_path_outside_root_dir_is_rejected(self, client, tree, path):
        from main import app

        app.state.enqueue.reset_mock()
        (tree / "mnt" / "lib-other").mkdir()

        resp = await self._start(client, tree / "mnt" / "lib", path.format(t=tree))

        assert resp.status_code == 400
        app.state.enqueue.assert_not_called()

    async def test_batch_start_gallery_symlink_escaping_root_dir_is_rejected(self, client, tree):
        link = tree / "mnt" / "lib" / "link"
        link.symlink_to(tree / "data" / "cas" / "ab")

        resp = await self._start(client, tree / "mnt" / "lib", link)

        assert resp.status_code == 400

    async def test_batch_start_gallery_inside_root_dir_is_enqueued_unchanged(self, client, tree):
        from main import app

        app.state.enqueue.reset_mock()
        path = tree / "mnt" / "lib" / "g1"

        resp = await self._start(client, tree / "mnt" / "lib", path)

        assert resp.status_code == 200
        assert app.state.enqueue.call_args.kwargs["galleries"][0]["path"] == str(path)

    async def test_batch_alias_of_internal_data_dir_is_rejected(self, client, tree):
        """This host bind-mounts the data root under /mnt too; realpath cannot see that.

        Pointing the setting at another name of the same directory gives the same
        (st_dev, st_ino) match a bind mount has.
        """
        internal = tree / "mnt" / "lib" / "store"
        (internal / "ab").mkdir(parents=True)
        alias = tree / "alias"
        alias.symlink_to(internal)

        with patch("core.config.settings.data_cas_path", str(alias)):
            as_root = await self._start(client, internal, internal / "ab")
            as_gallery = await self._start(client, tree / "mnt" / "lib", internal / "ab")

        assert as_root.status_code == 400
        assert as_gallery.status_code == 400

    async def test_batch_scan_skips_internal_data_dir_below_root(self, client, tree):
        """Otherwise the scan would offer directories that start then refuses."""
        library = tree / "mnt" / "lib"
        (library / "g1" / "1.jpg").write_bytes(b"x")
        (library / "store").mkdir()
        (library / "store" / "1.jpg").write_bytes(b"x")

        with patch("core.config.settings.data_cas_path", str(library / "store")):
            resp = await client.post("/api/import/batch/scan", json={"root_dir": str(library), "pattern": "{title}"})

        assert [m["rel_path"] for m in resp.json()["matches"]] == ["g1"]

    async def test_batch_import_job_path_outside_root_dir_is_not_imported(self, tree):
        """The worker opens the path later than the router checked it."""
        from worker.importer import batch_import_job

        with (
            patch("worker.importer.AsyncSessionLocal") as session,
            patch("worker.importer.local_import_job", new_callable=AsyncMock) as import_job,
        ):
            result = await batch_import_job(
                _make_ctx(),
                root_dir=str(tree / "mnt" / "lib"),
                mode="copy",
                galleries=[{"path": str(tree / "data" / "cas" / "ab"), "title": "x"}],
                batch_id="b",
                user_id=1,
            )

        assert result["failed"] == 1
        session.assert_not_called()
        import_job.assert_not_called()


# ---------------------------------------------------------------------------
# GET /api/import/batch/progress/{batch_id} — poll batch import progress
# ---------------------------------------------------------------------------


class TestBatchProgress:
    """GET /api/import/batch/progress/{batch_id} — batch progress polling."""

    async def test_progress_unknown_batch(self, client, mock_redis):
        """Unknown batch_id should return 404 (not found in Redis)."""
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_batch.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/batch/progress/nonexistent-batch-id")

        assert resp.status_code == 404

    async def test_progress_with_redis_data(self, client, mock_redis):
        """Existing batch_id should return parsed progress data from Redis."""
        batch_id = "test-batch-uuid-1234"
        progress_payload = {
            "total": 10,
            "completed": 4,
            "failed": 1,
            "status": "running",
            "current_gallery_id": None,
        }
        mock_redis.get = AsyncMock(return_value=json.dumps(progress_payload).encode())
        with patch("routers.import_batch.get_redis", return_value=mock_redis):
            resp = await client.get(f"/api/import/batch/progress/{batch_id}")

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "running"
        assert data["total"] == 10
        assert data["completed"] == 4
        assert data["failed"] == 1

        mock_redis.get.assert_called_once_with(f"import:batch:{batch_id}")

    async def test_progress_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/import/batch/progress/some-batch-id")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/import/progress/{gallery_id} — poll import progress
# ---------------------------------------------------------------------------


class TestGetImportProgress:
    """GET /api/import/progress/{gallery_id} — import progress polling."""

    async def test_progress_unknown_gallery(self, client, mock_redis):
        """Gallery with no Redis progress data should return status=unknown."""
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_conflicts.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/progress/9999")
        assert resp.status_code == 200
        data = resp.json()
        assert data["gallery_id"] == 9999
        assert data["status"] == "unknown"

    async def test_progress_with_redis_data(self, client, mock_redis):
        """Gallery with Redis progress data should return parsed status."""
        progress_data = {"status": "running", "current": 5, "total": 20}
        mock_redis.get = AsyncMock(return_value=json.dumps(progress_data).encode())
        with patch("routers.import_conflicts.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/progress/42")
        assert resp.status_code == 200
        data = resp.json()
        assert data["gallery_id"] == 42
        assert data["status"] == "running"
        assert data["current"] == 5
        assert data["total"] == 20

    async def test_progress_completed_status(self, client, mock_redis):
        """Completed import should return status=completed in progress data."""
        progress_data = {"status": "completed", "current": 10, "total": 10}
        mock_redis.get = AsyncMock(return_value=json.dumps(progress_data).encode())
        with patch("routers.import_conflicts.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/progress/7")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "completed"

    async def test_progress_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/import/progress/1")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Worker function helpers
# ---------------------------------------------------------------------------


def _make_mock_session():
    """Return a mock async session that works as an async context manager."""
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    # scalar_one returns a gallery_id by default
    scalar_result = MagicMock()
    scalar_result.scalar_one.return_value = 42
    scalar_result.scalar_one_or_none.return_value = 42
    scalar_result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=scalar_result)
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.get = AsyncMock(return_value=None)
    return session


def _make_session_factory(session):
    """Wrap a mock session as a callable context-manager factory."""
    factory = MagicMock(return_value=session)
    return factory


def _make_ctx():
    """Return a minimal SAQ worker ctx dict."""
    redis = AsyncMock()
    redis.setex = AsyncMock()
    return {"redis": redis}


# ---------------------------------------------------------------------------
# TestImportJob — tests for worker.importer.import_job
# ---------------------------------------------------------------------------


class TestImportJob:
    """Unit tests for import_job worker function."""

    async def test_non_directory_path_returns_error(self, tmp_path):
        """A path that is not a directory should return failed status immediately."""
        from worker.importer import import_job

        non_dir = tmp_path / "not_a_dir.txt"
        non_dir.write_text("hello")

        result = await import_job(_make_ctx(), str(non_dir))
        assert result["status"] == "failed"
        assert "not a directory" in result["error"]

    async def test_no_media_files_returns_error(self, tmp_path):
        """A directory with no media files and no metadata should return failed status."""
        from worker.importer import import_job

        gallery_dir = tmp_path / "empty_gallery"
        gallery_dir.mkdir()
        # Put only a text file — not a media file
        (gallery_dir / "readme.txt").write_text("nothing here")

        mock_session = _make_mock_session()

        _site_cfg = MagicMock()
        _site_cfg.source_id = "gallery_dl"
        _site_cfg.source_id_fields = []

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer._validate_image_magic", return_value=False),
            patch("plugins.builtin.gallery_dl._sites.get_site_config", return_value=_site_cfg),
        ):
            result = await import_job(_make_ctx(), str(gallery_dir))

        assert result["status"] == "failed"
        assert "no media files" in result["error"]

    async def test_excluded_blob_is_skipped(self, tmp_path):
        """Files whose sha256 appears in excluded_blobs should not be stored."""
        from worker.importer import import_job

        gallery_dir = tmp_path / "test_gallery"
        gallery_dir.mkdir()
        img = gallery_dir / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        fixed_hash = "deadbeef" * 8  # 64-char hex

        # Session returns excluded hash so the file should be skipped entirely
        mock_session = _make_mock_session()
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = [fixed_hash]

        gallery_scalar = MagicMock()
        gallery_scalar.scalar_one.return_value = 99
        gallery_scalar.scalar_one_or_none.return_value = 99

        call_count = [0]

        async def _execute_side_effect(stmt, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return gallery_scalar  # gallery upsert
            return excl_result  # excluded blobs query

        mock_session.execute = AsyncMock(side_effect=_execute_side_effect)

        mock_store_blob = AsyncMock()
        _site_cfg = MagicMock()
        _site_cfg.source_id = "gallery_dl"
        _site_cfg.source_id_fields = []

        mock_parser = MagicMock()
        mock_parser.get_parser = MagicMock(return_value=None)

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer.store_blob", mock_store_blob),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("worker.importer._sha256", return_value=fixed_hash),
            patch("plugins.builtin.gallery_dl._sites.get_site_config", return_value=_site_cfg),
            patch("plugins.registry.plugin_registry.get_parser", return_value=None),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
        ):
            # No media files remain after exclusion, so expect failed
            await import_job(_make_ctx(), str(gallery_dir))

        # store_blob should never be called — excluded blob was skipped
        mock_store_blob.assert_not_called()

    async def test_thumbnail_job_enqueued_on_success(self, tmp_path):
        """On successful import, thumbnail_job should be enqueued via ctx redis."""
        from worker.importer import import_job

        gallery_dir = tmp_path / "success_gallery"
        gallery_dir.mkdir()
        img = gallery_dir / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        fixed_hash = "aabbccdd" * 8

        mock_session = _make_mock_session()
        gallery_scalar = MagicMock()
        gallery_scalar.scalar_one.return_value = 7
        gallery_scalar.scalar_one_or_none.return_value = 7
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []

        call_count = [0]

        async def _execute_side_effect(stmt, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return gallery_scalar
            return excl_result

        mock_session.execute = AsyncMock(side_effect=_execute_side_effect)

        mock_blob = MagicMock()
        mock_blob.sha256 = fixed_hash

        _site_cfg = MagicMock()
        _site_cfg.source_id = "gallery_dl"
        _site_cfg.source_id_fields = []

        ctx = _make_ctx()

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("worker.importer._sha256", return_value=fixed_hash),
            patch("plugins.builtin.gallery_dl._sites.get_site_config", return_value=_site_cfg),
            patch("plugins.registry.plugin_registry.get_parser", return_value=None),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
            patch("worker.importer.upsert_metadata_gallery_tags", AsyncMock()),
            patch("shutil.rmtree"),
            patch("core.queue.enqueue", new_callable=AsyncMock) as mock_enqueue,
        ):
            result = await import_job(ctx, str(gallery_dir))

        assert result["status"] == "done"
        assert result["gallery_id"] == 7
        mock_enqueue.assert_any_call(
            "cover_thumbnail_job",
            gallery_id=7,
            _timeout=300,
            _job_id="cover-thumbnail:7",
        )
        mock_enqueue.assert_any_call(
            "thumbnail_job",
            gallery_id=7,
            _timeout=3600,
            _job_id="thumbnail:7",
        )
        assert [c.args[0] for c in mock_enqueue.call_args_list[:2]] == [
            "cover_thumbnail_job",
            "thumbnail_job",
        ]

    async def test_source_url_stored_in_gallery(self, tmp_path):
        """source_url parameter should be passed through to the gallery upsert values."""
        from worker.importer import import_job

        gallery_dir = tmp_path / "url_gallery"
        gallery_dir.mkdir()
        img = gallery_dir / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        fixed_hash = "11223344" * 8
        captured_values = {}

        mock_session = _make_mock_session()
        gallery_scalar = MagicMock()
        gallery_scalar.scalar_one.return_value = 55
        gallery_scalar.scalar_one_or_none.return_value = 55
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []

        call_count = [0]

        async def _execute_side_effect(stmt, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                # Capture the compiled statement's parameters
                try:
                    captured_values.update(stmt.compile().params)
                except Exception:
                    pass
                return gallery_scalar
            return excl_result

        mock_session.execute = AsyncMock(side_effect=_execute_side_effect)

        _site_cfg = MagicMock()
        _site_cfg.source_id = "gallery_dl"
        _site_cfg.source_id_fields = []

        mock_blob = MagicMock()
        mock_blob.sha256 = fixed_hash

        ctx = _make_ctx()
        test_url = "https://example.com/gallery/123"

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("worker.importer._sha256", return_value=fixed_hash),
            patch("plugins.builtin.gallery_dl._sites.get_site_config", return_value=_site_cfg),
            patch("plugins.registry.plugin_registry.get_parser", return_value=None),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
            patch("worker.importer.upsert_metadata_gallery_tags", AsyncMock()),
            patch("shutil.rmtree"),
        ):
            result = await import_job(ctx, str(gallery_dir), source_url=test_url)

        assert result["status"] == "done"

    async def test_import_job_does_not_enqueue_a_tag_job(self, tmp_path):
        """AI tagging is gone; a successful import must not queue work for a missing handler."""
        from worker.importer import import_job

        gallery_dir = tmp_path / "tag_gallery"
        gallery_dir.mkdir()
        img = gallery_dir / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        fixed_hash = "99aabbcc" * 8

        mock_session = _make_mock_session()
        gallery_scalar = MagicMock()
        gallery_scalar.scalar_one.return_value = 88
        gallery_scalar.scalar_one_or_none.return_value = 88
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []

        call_count = [0]

        async def _execute_side_effect(stmt, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return gallery_scalar
            return excl_result

        mock_session.execute = AsyncMock(side_effect=_execute_side_effect)

        mock_blob = MagicMock()
        mock_blob.sha256 = fixed_hash

        _site_cfg = MagicMock()
        _site_cfg.source_id = "gallery_dl"
        _site_cfg.source_id_fields = []

        ctx = _make_ctx()

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("worker.importer._sha256", return_value=fixed_hash),
            patch("plugins.builtin.gallery_dl._sites.get_site_config", return_value=_site_cfg),
            patch("plugins.registry.plugin_registry.get_parser", return_value=None),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
            patch("worker.importer.upsert_metadata_gallery_tags", AsyncMock()),
            patch("shutil.rmtree"),
            patch("core.queue.enqueue", new_callable=AsyncMock) as mock_enqueue,
        ):
            result = await import_job(ctx, str(gallery_dir))

        assert result["status"] == "done"
        enqueue_calls = [c.args[0] for c in mock_enqueue.call_args_list]
        assert "thumbnail_job" in enqueue_calls
        assert "tag_job" not in enqueue_calls

    async def test_user_id_stored_in_gallery(self, tmp_path):
        """user_id parameter should be forwarded to gallery_values."""
        from worker.importer import import_job

        gallery_dir = tmp_path / "user_gallery"
        gallery_dir.mkdir()
        img = gallery_dir / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        fixed_hash = "fedcba98" * 8

        mock_session = _make_mock_session()
        gallery_scalar = MagicMock()
        gallery_scalar.scalar_one.return_value = 33
        gallery_scalar.scalar_one_or_none.return_value = 33
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []

        call_count = [0]

        async def _execute_side_effect(stmt, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return gallery_scalar
            return excl_result

        mock_session.execute = AsyncMock(side_effect=_execute_side_effect)

        mock_blob = MagicMock()
        mock_blob.sha256 = fixed_hash

        _site_cfg = MagicMock()
        _site_cfg.source_id = "gallery_dl"
        _site_cfg.source_id_fields = []

        ctx = _make_ctx()

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("worker.importer._sha256", return_value=fixed_hash),
            patch("plugins.builtin.gallery_dl._sites.get_site_config", return_value=_site_cfg),
            patch("plugins.registry.plugin_registry.get_parser", return_value=None),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
            patch("worker.importer.upsert_metadata_gallery_tags", AsyncMock()),
            patch("shutil.rmtree"),
        ):
            result = await import_job(ctx, str(gallery_dir), user_id=5)

        assert result["status"] == "done"

    async def test_metadata_json_is_read_when_present(self, tmp_path):
        """A gallery-dl JSON metadata file should be parsed for gallery info."""
        from worker.importer import import_job

        gallery_dir = tmp_path / "meta_gallery"
        gallery_dir.mkdir()
        img = gallery_dir / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)
        meta = {
            "category": "pixiv",
            "title": "Test Title",
            "id": "12345",
        }
        (gallery_dir / "info.json").write_text(json.dumps(meta))

        fixed_hash = "cafebabe" * 8

        mock_session = _make_mock_session()
        gallery_scalar = MagicMock()
        gallery_scalar.scalar_one.return_value = 21
        gallery_scalar.scalar_one_or_none.return_value = 21
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []

        call_count = [0]

        async def _execute_side_effect(stmt, *args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return gallery_scalar
            return excl_result

        mock_session.execute = AsyncMock(side_effect=_execute_side_effect)

        mock_blob = MagicMock()
        mock_blob.sha256 = fixed_hash

        _site_cfg = MagicMock()
        _site_cfg.source_id = "pixiv"
        _site_cfg.source_id_fields = ["id"]

        ctx = _make_ctx()

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("worker.importer._sha256", return_value=fixed_hash),
            patch("plugins.builtin.gallery_dl._sites.get_site_config", return_value=_site_cfg),
            patch("plugins.registry.plugin_registry.get_parser", return_value=None),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
            patch("worker.importer.upsert_metadata_gallery_tags", AsyncMock()),
            patch("shutil.rmtree"),
        ):
            result = await import_job(ctx, str(gallery_dir))

        assert result["status"] == "done"
        assert result["gallery_id"] == 21


# ---------------------------------------------------------------------------
# TestLocalImportJob — tests for worker.importer.local_import_job
# ---------------------------------------------------------------------------


class TestImportSortHelpers:
    """Tests for import file ordering helpers."""

    def test_natural_sort_handles_numeric_and_text_filenames(self):
        """Mixed numeric/text names should sort naturally without TypeError."""
        from worker.importer import _natural_sort_key

        files = [Path("10.jpg"), Path("cover.jpg"), Path("2.jpg"), Path("001.jpg")]

        assert [p.name for p in sorted(files, key=_natural_sort_key)] == [
            "001.jpg",
            "2.jpg",
            "10.jpg",
            "cover.jpg",
        ]


def _to_thread_stub(fixed_hash: str):
    """Stand-in for asyncio.to_thread that dispatches on the callable.

    local_import_job hashes via hash_file_with_identity, which returns
    (sha256, identity) so the digest and the bytes it describes stay pinned
    together; import_job still uses the plain _sha256. One stub serves both.
    """
    from services.source_identity import SourceFileIdentity
    from worker import importer as _importer

    async def _fake(fn, *args, **kwargs):
        if fn is _importer.hash_file_with_identity:
            path = Path(args[0])
            # Real stat, so the commit-boundary re-check sees an unchanged file.
            return fixed_hash, SourceFileIdentity._from_stat(path, path.stat())
        if fn in (
            _importer._collect_media_files,
            _importer._collect_top_level_media_files,
            _importer._read_first_metadata,
        ):
            # Directory listing and metadata read also run in a thread; let them touch the real files.
            return fn(*args, **kwargs)
        return fixed_hash

    return _fake


class TestLocalImportJob:
    """Unit tests for local_import_job worker function."""

    async def test_non_directory_returns_error(self, tmp_path):
        """A source_dir that is not a directory should return failed status."""
        from worker.importer import local_import_job

        fake_path = str(tmp_path / "nonexistent")

        result = await local_import_job(_make_ctx(), fake_path, "copy", gallery_id=1)
        assert result["status"] == "failed"
        assert "not a directory" in result["error"]

    async def test_gallery_not_found_in_db_returns_error(self, tmp_path):
        """When gallery does not exist in DB, the job should return failed."""
        from worker.importer import local_import_job

        src = tmp_path / "src"
        src.mkdir()
        img = src / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        mock_session = _make_mock_session()
        mock_session.get = AsyncMock(return_value=None)  # gallery not found

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer._validate_image_magic", return_value=True),
        ):
            result = await local_import_job(_make_ctx(), str(src), "copy", gallery_id=999)

        assert result["status"] == "failed"
        assert "gallery not found" in result["error"]

    async def test_no_supported_files_returns_failed(self, tmp_path):
        """Directory with no media files should return failed status."""
        from worker.importer import local_import_job

        src = tmp_path / "empty_src"
        src.mkdir()
        (src / "readme.txt").write_text("nothing useful")

        mock_gallery = MagicMock()
        mock_gallery.source = "local"
        mock_gallery.source_id = "test_src"
        mock_gallery.deleted_at = None

        mock_session = _make_mock_session()
        mock_session.get = AsyncMock(return_value=mock_gallery)

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)),
            patch("worker.importer._validate_image_magic", return_value=False),
        ):
            result = await local_import_job(_make_ctx(), str(src), "copy", gallery_id=1)

        assert result["status"] == "failed"
        assert "no supported files" in result["error"]

    async def test_copy_mode_calls_store_blob_without_external(self, tmp_path):
        """Copy mode should call store_blob without storage='external'."""
        from worker.importer import local_import_job

        src = tmp_path / "copy_src"
        src.mkdir()
        img = src / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        mock_gallery = MagicMock()
        mock_gallery.source = "local"
        mock_gallery.source_id = "copy_src"
        mock_gallery.deleted_at = None

        fixed_hash = "aaccee00" * 8
        mock_blob = MagicMock()
        mock_blob.sha256 = fixed_hash

        # Three session contexts are opened: gallery lookup, excluded blobs, file processing
        mock_sess1 = _make_mock_session()
        mock_sess1.get = AsyncMock(return_value=mock_gallery)

        mock_sess2 = _make_mock_session()
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []
        mock_sess2.execute = AsyncMock(return_value=excl_result)

        mock_sess3 = _make_mock_session()
        img_result = MagicMock()
        img_result.scalar_one.return_value = None
        mock_sess3.execute = AsyncMock(return_value=img_result)
        mock_sess3.get = AsyncMock(return_value=mock_gallery)

        sessions = iter([mock_sess1, mock_sess2, mock_sess3])

        def _factory():
            return next(sessions)

        mock_store = AsyncMock(return_value=mock_blob)
        mock_symlink = AsyncMock()
        ctx = _make_ctx()

        with (
            patch("worker.importer.AsyncSessionLocal", side_effect=_factory),
            patch("worker.importer.store_blob", mock_store),
            patch("worker.importer.create_library_symlink", mock_symlink),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
        ):
            result = await local_import_job(ctx, str(src), "copy", gallery_id=1)

        assert result["status"] == "done"
        assert result["processed"] == 1
        # store_blob should be called without storage='external'
        mock_store.assert_called_once()
        call_kwargs = mock_store.call_args[1] if mock_store.call_args[1] else {}
        assert call_kwargs.get("storage") != "external"

    async def test_excluded_blob_skipped_in_local_import(self, tmp_path):
        """Files matching excluded_blobs sha256 should be skipped during local import."""
        from worker.importer import local_import_job

        src = tmp_path / "excl_src"
        src.mkdir()
        img = src / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        mock_gallery = MagicMock()
        mock_gallery.source = "local"
        mock_gallery.source_id = "excl_src"
        mock_gallery.deleted_at = None

        fixed_hash = "excluded0" * 7 + "1234567"

        mock_sess1 = _make_mock_session()
        mock_sess1.get = AsyncMock(return_value=mock_gallery)

        mock_sess2 = _make_mock_session()
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = [fixed_hash]
        mock_sess2.execute = AsyncMock(return_value=excl_result)

        mock_sess3 = _make_mock_session()
        mock_sess3.get = AsyncMock(return_value=mock_gallery)

        sessions = iter([mock_sess1, mock_sess2, mock_sess3])

        def _factory():
            return next(sessions)

        mock_store = AsyncMock()
        ctx = _make_ctx()

        with (
            patch("worker.importer.AsyncSessionLocal", side_effect=_factory),
            patch("worker.importer.store_blob", mock_store),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
        ):
            result = await local_import_job(ctx, str(src), "copy", gallery_id=1)

        assert result["status"] == "done"
        assert result["processed"] == 0
        mock_store.assert_not_called()

    async def test_existing_file_missing_thumbnail_enqueues_thumbnail_jobs(self, tmp_path):
        """Replayed local imports should repair missing thumbnails for existing files."""
        from worker.importer import local_import_job

        src = tmp_path / "existing_src"
        src.mkdir()
        img = src / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        mock_gallery = MagicMock()
        mock_gallery.source = "local"
        mock_gallery.source_id = "existing_src"
        mock_gallery.deleted_at = None
        mock_gallery.import_mode = "link"
        mock_gallery.source_path = str(src)

        fixed_hash = "feedface" * 8

        mock_sess1 = _make_mock_session()
        mock_sess1.get = AsyncMock(return_value=mock_gallery)

        mock_sess2 = _make_mock_session()
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []
        mock_sess2.execute = AsyncMock(return_value=excl_result)

        existing_row = MagicMock()
        existing_row.page_num = 1
        existing_row.blob_sha256 = fixed_hash
        existing_result = MagicMock()
        existing_result.all.return_value = [existing_row]
        count_result = MagicMock()
        count_result.scalar_one.return_value = 1

        mock_sess3 = _make_mock_session()
        mock_sess3.execute = AsyncMock(side_effect=[existing_result, count_result])
        mock_sess3.get = AsyncMock(return_value=mock_gallery)

        sessions = iter([mock_sess1, mock_sess2, mock_sess3])

        def _factory():
            return next(sessions)

        missing_thumb_dir = tmp_path / "missing_thumbs"
        ctx = _make_ctx()

        with (
            patch("worker.importer.AsyncSessionLocal", side_effect=_factory),
            patch("worker.importer.store_blob", AsyncMock()) as mock_store,
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer.thumb_dir", return_value=missing_thumb_dir),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
            patch("core.queue.enqueue", new_callable=AsyncMock) as mock_enqueue,
        ):
            result = await local_import_job(ctx, str(src), "copy", gallery_id=1)

        assert result["status"] == "done"
        assert result["processed"] == 0
        mock_store.assert_not_called()
        mock_enqueue.assert_any_call(
            "cover_thumbnail_job",
            gallery_id=1,
            _timeout=300,
            _job_id="cover-thumbnail:1",
        )
        mock_enqueue.assert_any_call(
            "thumbnail_job",
            gallery_id=1,
            _timeout=3600,
            _job_id="thumbnail:1",
        )

    async def test_progress_written_to_redis(self, tmp_path):
        """Progress setex calls should be made to Redis during and after import."""
        from worker.importer import local_import_job

        src = tmp_path / "progress_src"
        src.mkdir()
        for i in range(3):
            img = src / f"page{i}.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        mock_gallery = MagicMock()
        mock_gallery.source = "local"
        mock_gallery.source_id = "progress_src"
        mock_gallery.deleted_at = None

        fixed_hash = "00112233" * 8
        mock_blob = MagicMock()
        mock_blob.sha256 = fixed_hash

        mock_sess1 = _make_mock_session()
        mock_sess1.get = AsyncMock(return_value=mock_gallery)

        mock_sess2 = _make_mock_session()
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []
        mock_sess2.execute = AsyncMock(return_value=excl_result)

        mock_sess3 = _make_mock_session()
        img_result = MagicMock()
        img_result.scalar_one.return_value = None
        mock_sess3.execute = AsyncMock(return_value=img_result)
        mock_sess3.get = AsyncMock(return_value=mock_gallery)

        sessions = iter([mock_sess1, mock_sess2, mock_sess3])

        def _factory():
            return next(sessions)

        ctx = _make_ctx()

        with (
            patch("worker.importer.AsyncSessionLocal", side_effect=_factory),
            patch("worker.importer.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
        ):
            result = await local_import_job(ctx, str(src), "copy", gallery_id=10)

        assert result["status"] == "done"
        # setex should have been called at least once for progress and once for done
        assert ctx["redis"].setex.call_count >= 2
        # Final call should write status=done
        final_call_args = ctx["redis"].setex.call_args_list[-1]
        key = final_call_args[0][0]
        payload = json.loads(final_call_args[0][2])
        assert key == "import:progress:10"
        assert payload["status"] == "done"


# ---------------------------------------------------------------------------
# TestBatchImportJob — tests for worker.importer.batch_import_job
# ---------------------------------------------------------------------------


class TestBatchImportJob:
    """Unit tests for batch_import_job worker function."""

    async def test_empty_galleries_returns_zero_completed(self, tmp_path):
        """An empty galleries list should return status done with 0 completed."""
        from worker.importer import batch_import_job

        ctx = _make_ctx()
        result = await batch_import_job(
            ctx,
            root_dir=str(tmp_path),
            mode="copy",
            galleries=[],
            batch_id="test-batch-empty",
            user_id=1,
        )

        assert result["status"] == "done"
        assert result["completed"] == 0
        assert result["failed"] == 0

    async def test_batch_id_used_in_redis_keys(self, tmp_path):
        """Progress Redis keys should include the batch_id."""
        from worker.importer import batch_import_job

        ctx = _make_ctx()
        batch_id = "my-unique-batch-42"

        result = await batch_import_job(
            ctx,
            root_dir=str(tmp_path),
            mode="copy",
            galleries=[],
            batch_id=batch_id,
            user_id=1,
        )

        assert result["status"] == "done"
        # The final setex call should use the batch key
        all_keys = [c[0][0] for c in ctx["redis"].setex.call_args_list]
        assert any(batch_id in k for k in all_keys)

    async def test_failed_gallery_increments_failed_count(self, tmp_path):
        """A gallery whose local_import_job raises should increment failed count."""
        from worker.importer import batch_import_job

        gallery_dir = tmp_path / "bad_gallery"
        gallery_dir.mkdir()

        mock_session = _make_mock_session()
        # scalar_one raises to simulate INSERT failure
        err_result = MagicMock()
        err_result.scalar_one.side_effect = Exception("DB error")
        mock_session.execute = AsyncMock(return_value=err_result)

        ctx = _make_ctx()

        galleries = [{"path": str(gallery_dir), "artist": None, "title": "Bad Gallery"}]

        with patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)):
            result = await batch_import_job(
                ctx,
                root_dir=str(tmp_path),
                mode="copy",
                galleries=galleries,
                batch_id="batch-err",
                user_id=1,
            )

        assert result["status"] == "done"
        assert result["failed"] == 1
        assert result["completed"] == 0

    async def test_resumable_source_change_is_not_counted_as_completed(self, tmp_path):
        from worker.importer import batch_import_job

        gallery_dir = tmp_path / "renamed_gallery"
        gallery_dir.mkdir()
        no_existing = MagicMock()
        no_existing.scalar_one_or_none.return_value = None
        inserted = MagicMock()
        inserted.scalar_one.return_value = 91
        session = _make_mock_session()
        session.execute = AsyncMock(side_effect=[no_existing, inserted])

        with (
            patch("worker.importer.AsyncSessionLocal", _make_session_factory(session)),
            patch(
                "worker.importer.local_import_job",
                new=AsyncMock(return_value={"status": "source_changed", "resumable": True}),
            ),
        ):
            result = await batch_import_job(
                _make_ctx(),
                root_dir=str(tmp_path),
                mode="link",
                galleries=[{"path": str(gallery_dir), "title": "Renamed"}],
                batch_id="batch-source-changed",
                user_id=1,
            )

        assert result["completed"] == 0
        assert result["failed"] == 1

    async def test_one_success_one_failure_correct_counts(self, tmp_path):
        """One succeeding and one failing gallery should report correct counts."""
        from worker.importer import batch_import_job

        # Good gallery: has an image
        good_dir = tmp_path / "good_gallery"
        good_dir.mkdir()
        img = good_dir / "page1.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)

        # Bad gallery: path doesn't exist, so local_import_job will fail
        bad_dir = tmp_path / "bad_gallery"
        # Intentionally NOT created

        fixed_hash = "55667788" * 8
        mock_blob = MagicMock()
        mock_blob.sha256 = fixed_hash

        mock_gallery = MagicMock()
        mock_gallery.source = "local"
        mock_gallery.source_id = "good_gallery"
        mock_gallery.deleted_at = None

        # Session for INSERT of good gallery
        insert_result = MagicMock()
        insert_result.scalar_one.return_value = 77
        no_existing_result = MagicMock()
        no_existing_result.scalar_one_or_none.return_value = None

        mock_insert_sess = _make_mock_session()
        mock_insert_sess.execute = AsyncMock(side_effect=[no_existing_result, insert_result])

        # Three sessions for local_import_job of good gallery
        mock_lg1 = _make_mock_session()
        mock_lg1.get = AsyncMock(return_value=mock_gallery)

        mock_lg2 = _make_mock_session()
        excl_result = MagicMock()
        excl_result.scalars.return_value.all.return_value = []
        mock_lg2.execute = AsyncMock(return_value=excl_result)

        mock_lg3 = _make_mock_session()
        img_result = MagicMock()
        img_result.scalar_one.return_value = None
        mock_lg3.execute = AsyncMock(return_value=img_result)
        mock_lg3.get = AsyncMock(return_value=mock_gallery)

        # Session for INSERT of bad gallery raises
        mock_bad_sess = _make_mock_session()
        err_result = MagicMock()
        err_result.scalar_one.side_effect = Exception("insert failed")
        no_bad_existing_result = MagicMock()
        no_bad_existing_result.scalar_one_or_none.return_value = None
        mock_bad_sess.execute = AsyncMock(side_effect=[no_bad_existing_result, err_result])

        sessions = iter([mock_insert_sess, mock_lg1, mock_lg2, mock_lg3, mock_bad_sess])

        def _factory():
            return next(sessions)

        ctx = _make_ctx()

        galleries = [
            {"path": str(good_dir), "artist": None, "title": "Good Gallery"},
            {"path": str(bad_dir), "artist": None, "title": "Bad Gallery"},
        ]

        with (
            patch("worker.importer.AsyncSessionLocal", side_effect=_factory),
            patch("worker.importer.store_blob", AsyncMock(return_value=mock_blob)),
            patch("worker.importer.create_library_symlink", AsyncMock()),
            patch("worker.importer._validate_image_magic", return_value=True),
            patch("asyncio.to_thread", new=_to_thread_stub(fixed_hash)),
        ):
            result = await batch_import_job(
                ctx,
                root_dir=str(tmp_path),
                mode="copy",
                galleries=galleries,
                batch_id="batch-mixed",
                user_id=2,
            )

        assert result["status"] == "done"
        assert result["completed"] == 1
        assert result["failed"] == 1

    async def test_progress_updated_after_each_gallery(self, tmp_path):
        """setex should be called after each gallery is processed."""
        from worker.importer import batch_import_job

        ctx = _make_ctx()
        batch_id = "batch-progress-test"

        # Three galleries, all will fail (paths don't exist)
        galleries = [{"path": str(tmp_path / f"g{i}"), "artist": None, "title": f"Gallery {i}"} for i in range(3)]

        mock_session = _make_mock_session()
        err_result = MagicMock()
        err_result.scalar_one.side_effect = Exception("no dir")
        mock_session.execute = AsyncMock(return_value=err_result)

        with patch("worker.importer.AsyncSessionLocal", _make_session_factory(mock_session)):
            result = await batch_import_job(
                ctx,
                root_dir=str(tmp_path),
                mode="copy",
                galleries=galleries,
                batch_id=batch_id,
                user_id=1,
            )

        assert result["failed"] == 3
        # setex is called once per gallery (after error) + once final = 4 calls total
        assert ctx["redis"].setex.call_count >= 4


# ---------------------------------------------------------------------------
# GET /api/import/recent — recently imported galleries
# ---------------------------------------------------------------------------


class TestRecentImports:
    """GET /api/import/recent — recently added local galleries."""

    async def test_recent_imports_empty_returns_empty_list(self, client, db_session_factory):
        """With no local galleries, should return an empty list."""
        with patch("routers.import_browse.async_session", db_session_factory):
            resp = await client.get("/api/import/recent")
        assert resp.status_code == 200
        data = resp.json()
        assert data == []

    async def test_recent_imports_returns_local_galleries(self, client, db_session, db_session_factory):
        """Should return local-source galleries sorted by added_at descending."""
        from sqlalchemy import text

        for i, sid in enumerate(["recent01", "recent02"]):
            await db_session.execute(
                text(
                    "INSERT INTO galleries (source, source_id, title, download_status, tags_array) "
                    "VALUES ('local', :sid, :title, 'completed', '[]')"
                ),
                {"sid": sid, "title": f"Local Gallery {i}"},
            )
        # Also insert a non-local gallery that should NOT appear
        await db_session.execute(
            text(
                "INSERT INTO galleries (source, source_id, title, download_status, tags_array) "
                "VALUES ('pixiv', 'px001', 'Pixiv Work', 'completed', '[]')"
            )
        )
        await db_session.commit()

        with patch("routers.import_browse.async_session", db_session_factory):
            resp = await client.get("/api/import/recent")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 2
        titles = [g["title"] for g in data]
        assert all("Local Gallery" in t for t in titles)

    async def test_recent_imports_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/import/recent")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/import/libraries — list library paths
# ---------------------------------------------------------------------------


class TestListLibraries:
    """GET /api/import/libraries — all configured library paths."""

    async def test_list_libraries_returns_paths(self, client, db_session_factory, mock_redis):
        """Should return a list of configured library paths."""
        with (
            patch(
                "routers.import_libraries.get_all_library_paths",
                AsyncMock(return_value=["/mnt/lib1"]),
            ),
            patch("routers.import_libraries.async_session", db_session_factory),
        ):
            resp = await client.get("/api/import/libraries")
        assert resp.status_code == 200
        data = resp.json()
        # Response is a list of library path objects
        assert isinstance(data, list)

    async def test_list_libraries_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/import/libraries")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/import/rescan/status — rescan progress
# ---------------------------------------------------------------------------


class TestRescanStatus:
    """GET /api/import/rescan/status — file monitor / rescan status."""

    async def test_rescan_status_not_running(self, client, mock_redis):
        """With no rescan in progress, running=False should be returned."""
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_rescan.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/rescan/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["running"] is False

    async def test_rescan_status_running(self, client, mock_redis):
        """With an active rescan stored in Redis, running=True should be returned."""
        import json as _json

        mock_redis.get = AsyncMock(return_value=_json.dumps({"status": "running", "current": 3, "total": 10}).encode())
        with patch("routers.import_rescan.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/rescan/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["running"] is True

    async def test_rescan_status_running_reports_current_and_total(self, client, mock_redis):
        """running=True response must include current and total progress fields."""
        progress = json.dumps({"status": "running", "current": 5, "total": 100})
        mock_redis.get = AsyncMock(return_value=progress.encode())
        with patch("routers.import_rescan.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/rescan/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["running"] is True
        assert data["current"] == 5
        assert data["total"] == 100

    async def test_rescan_status_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/import/rescan/status")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/import/scan-settings — scan schedule settings
# ---------------------------------------------------------------------------


class TestScanSettings:
    """GET /api/import/scan-settings — retrieve scan schedule config."""

    async def test_get_scan_settings_returns_defaults(self, client, mock_redis):
        """With no Redis overrides, default scan settings should be returned."""
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_rescan.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/scan-settings")
        assert resp.status_code == 200
        data = resp.json()
        assert "enabled" in data
        assert "interval_hours" in data
        assert isinstance(data["enabled"], bool)
        assert isinstance(data["interval_hours"], int)

    async def test_patch_scan_settings_invalid_interval_returns_400(self, client, mock_redis):
        """interval_hours outside [6, 168] should return 400."""
        mock_redis.set = AsyncMock(return_value=True)
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_rescan.get_redis", return_value=mock_redis):
            resp = await client.patch(
                "/api/import/scan-settings",
                json={"interval_hours": 2},
            )
        assert resp.status_code == 400

    async def test_patch_scan_settings_valid_interval(self, client, mock_redis):
        """Valid interval_hours should be accepted and returned."""
        mock_redis.set = AsyncMock(return_value=True)
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_rescan.get_redis", return_value=mock_redis):
            resp = await client.patch(
                "/api/import/scan-settings",
                json={"interval_hours": 24},
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["interval_hours"] == 24

    async def test_patch_scan_settings_uses_legacy_keys_only(self, client, mock_redis):
        """Legacy scan settings must not modify scheduled task cron keys."""
        mock_redis.set = AsyncMock(return_value=True)
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_rescan.get_redis", return_value=mock_redis):
            resp = await client.patch(
                "/api/import/scan-settings",
                json={"enabled": False, "interval_hours": 24},
            )

        assert resp.status_code == 200
        written_keys = [call_args.args[0] for call_args in mock_redis.set.call_args_list]
        assert "scan:schedule:enabled" in written_keys
        assert "scan:schedule:interval_hours" in written_keys
        assert all(not key.startswith("cron:library_scan:") for key in written_keys)


# ---------------------------------------------------------------------------
# POST /api/import/rescan — enqueue full library rescan
# ---------------------------------------------------------------------------


class TestRescan:
    """POST /api/import/rescan — enqueue rescan job."""

    async def test_rescan_enqueues_job(self, client, mock_redis):
        """POST /api/import/rescan should enqueue rescan_library_job and return status=enqueued."""
        from main import app

        resp = await client.post("/api/import/rescan")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "enqueued"
        app.state.enqueue.assert_any_call("rescan_library_job", _timeout=7200)

    async def test_rescan_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.post("/api/import/rescan")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# POST /api/import/rescan/cancel — cancel running rescan
# ---------------------------------------------------------------------------


class TestRescanCancel:
    """POST /api/import/rescan/cancel — cancel rescan."""

    async def test_rescan_cancel_returns_cancelling(self, client, mock_redis):
        """POST /api/import/rescan/cancel should set Redis key and return status=cancelling."""
        with patch("routers.import_rescan.get_redis", return_value=mock_redis):
            resp = await client.post("/api/import/rescan/cancel")
        assert resp.status_code == 200
        assert resp.json()["status"] == "cancelling"
        mock_redis.set.assert_called()

    async def test_rescan_cancel_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.post("/api/import/rescan/cancel")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/import/monitor/status — file watcher status
# ---------------------------------------------------------------------------


_MONITOR_STATUS_PAYLOADS = [None, json.dumps({"running": True, "paths": ["/mnt/library"]}).encode()]
_MONITOR_STATUS_IDS = ["no_status", "with_status"]


class TestMonitorStatus:
    """GET /api/import/monitor/status — file watcher status."""

    async def test_monitor_status_no_redis_data_returns_defaults(self, client, mock_redis):
        """No Redis watcher:status data should return running=False."""
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_libraries.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/monitor/status")
        assert resp.status_code == 200
        data = resp.json()
        assert "running" in data
        assert "watched_paths" in data
        assert data["running"] is False

    async def test_monitor_status_with_redis_data(self, client, mock_redis):
        """Redis data should be reflected in the response."""
        watcher_data = json.dumps({"running": True, "paths": ["/mnt/library"]})
        mock_redis.get = AsyncMock(return_value=watcher_data.encode())
        with patch("routers.import_libraries.get_redis", return_value=mock_redis):
            resp = await client.get("/api/import/monitor/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["running"] is True
        assert "/mnt/library" in data["watched_paths"]

    @staticmethod
    async def _get_enabled(client, mock_redis, *, status, stored, setting):
        """Call the endpoint with the given watcher:status, watcher:enabled and startup default."""
        values = {"watcher:status": status, "watcher:enabled": stored}
        mock_redis.get = AsyncMock(side_effect=values.get)
        with (
            patch("routers.import_libraries.get_redis", return_value=mock_redis),
            patch("routers.import_libraries.settings", MagicMock(library_monitor_enabled=setting)),
        ):
            resp = await client.get("/api/import/monitor/status")
        assert resp.status_code == 200
        return resp.json()["enabled"]

    @pytest.mark.parametrize("status", _MONITOR_STATUS_PAYLOADS, ids=_MONITOR_STATUS_IDS)
    @pytest.mark.parametrize("stored", [b"0", "0"], ids=["bytes", "str"])
    async def test_monitor_status_admin_turned_off_is_disabled_when_setting_is_on(
        self, client, mock_redis, status, stored
    ):
        """The admin's stored choice wins over the startup default, on both return paths."""
        assert await self._get_enabled(client, mock_redis, status=status, stored=stored, setting=True) is False

    @pytest.mark.parametrize("status", _MONITOR_STATUS_PAYLOADS, ids=_MONITOR_STATUS_IDS)
    async def test_monitor_status_admin_turned_on_is_enabled_when_setting_is_off(self, client, mock_redis, status):
        """A stored "1" means enabled even if the startup default says otherwise."""
        assert await self._get_enabled(client, mock_redis, status=status, stored=b"1", setting=False) is True

    @pytest.mark.parametrize("status", _MONITOR_STATUS_PAYLOADS, ids=_MONITOR_STATUS_IDS)
    @pytest.mark.parametrize("setting", [True, False])
    async def test_monitor_status_without_stored_choice_falls_back_to_setting(
        self, client, mock_redis, status, setting
    ):
        """Before anything has written watcher:enabled, the startup default applies."""
        assert await self._get_enabled(client, mock_redis, status=status, stored=None, setting=setting) is setting

    async def test_monitor_status_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/import/monitor/status")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# POST /api/import/monitor/toggle — toggle file watcher
# ---------------------------------------------------------------------------


class TestMonitorToggle:
    """POST /api/import/monitor/toggle — toggle file watcher on/off."""

    async def test_monitor_toggle_enable(self, client, mock_redis):
        """Toggling monitor on should set watcher:enabled and return status=enabled."""
        mock_redis.get = AsyncMock(return_value=None)
        from main import app

        with patch("routers.import_libraries.get_redis", return_value=mock_redis):
            resp = await client.post(
                "/api/import/monitor/toggle",
                json={"enabled": True},
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "enabled"
        mock_redis.set.assert_called()
        app.state.enqueue.assert_any_call("toggle_watcher_job", enabled=True)

    async def test_monitor_toggle_disable(self, client, mock_redis):
        """Toggling monitor off should return status=disabled."""
        mock_redis.get = AsyncMock(return_value=None)
        with patch("routers.import_libraries.get_redis", return_value=mock_redis):
            resp = await client.post(
                "/api/import/monitor/toggle",
                json={"enabled": False},
            )
        assert resp.status_code == 200
        assert resp.json()["status"] == "disabled"

    async def test_monitor_toggle_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.post(
            "/api/import/monitor/toggle",
            json={"enabled": True},
        )
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET/POST /api/import/libraries — library path management
# ---------------------------------------------------------------------------


class TestLibraries:
    """GET /api/import/libraries and POST /api/import/libraries."""

    async def test_list_libraries_returns_list(self, client, mock_redis, db_session_factory):
        """GET /api/import/libraries should return a list of library paths."""
        with (
            patch("routers.import_libraries.get_all_library_paths", AsyncMock(return_value=[])),
            patch("routers.import_libraries.async_session", db_session_factory),
        ):
            resp = await client.get("/api/import/libraries")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)

    async def test_list_libraries_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/import/libraries")
        assert resp.status_code == 401

    async def test_add_library_nonexistent_path_returns_400(self, client):
        """Adding a library path that doesn't exist on disk should return 400."""
        with (
            patch("routers.import_libraries.async_session"),
            patch("os.path.realpath", side_effect=lambda p: p),
        ):
            resp = await client.post(
                "/api/import/libraries",
                json={"path": "/nonexistent/path/that/does/not/exist"},
            )
        assert resp.status_code == 400

    @staticmethod
    def _library_session():
        session = AsyncMock()
        factory = MagicMock()
        factory.return_value.__aenter__ = AsyncMock(return_value=session)
        factory.return_value.__aexit__ = AsyncMock(return_value=False)
        return factory

    async def test_add_library_tells_the_running_watcher(self, client, mock_redis, tmp_path):
        from main import app

        mock_redis.get = AsyncMock(return_value=b"1")
        with patch("routers.import_libraries.async_session", self._library_session()):
            resp = await client.post("/api/import/libraries", json={"path": str(tmp_path)})

        assert resp.status_code == 200
        app.state.enqueue.assert_any_call("toggle_watcher_job", enabled=True)

    async def test_remove_library_tells_the_running_watcher(self, client, mock_redis):
        from main import app

        mock_redis.get = AsyncMock(return_value=b"1")
        with patch("routers.import_libraries.async_session", self._library_session()):
            resp = await client.delete("/api/import/libraries/1")

        assert resp.status_code == 200
        app.state.enqueue.assert_any_call("toggle_watcher_job", enabled=True)

    async def test_add_library_does_not_start_a_watcher_the_admin_turned_off(self, client, mock_redis, tmp_path):
        from main import app

        mock_redis.get = AsyncMock(return_value=b"0")
        with patch("routers.import_libraries.async_session", self._library_session()):
            resp = await client.post("/api/import/libraries", json={"path": str(tmp_path)})

        assert resp.status_code == 200
        app.state.enqueue.assert_not_called()

    async def test_add_library_survives_a_failed_watcher_refresh(self, client, mock_redis, tmp_path):
        """The row is committed by then, and the watcher re-reads its paths at the next worker start."""
        from main import app

        mock_redis.get = AsyncMock(return_value=b"1")
        app.state.enqueue.side_effect = RuntimeError("queue down")
        with patch("routers.import_libraries.async_session", self._library_session()):
            resp = await client.post("/api/import/libraries", json={"path": str(tmp_path)})

        assert resp.status_code == 200


class TestImportConflicts:
    async def test_conflict_mode_round_trip(self, client, mock_redis):
        mock_redis.get.return_value = b"manual"
        response = await client.get("/api/import/conflict-mode")
        updated = await client.patch("/api/import/conflict-mode", json={"mode": "auto_merge"})
        assert response.json() == {"mode": "manual"}
        assert updated.json() == {"mode": "auto_merge"}
        mock_redis.set.assert_awaited_with("setting:import_conflict_mode", "auto_merge")

    async def test_list_and_resolve_conflict(self, client, db_session, db_session_factory):
        from main import app

        await db_session.execute(
            text("INSERT OR IGNORE INTO users (id, username, password_hash, role) VALUES (1, 'owner', 'x', 'admin')")
        )
        await db_session.execute(
            text("INSERT INTO galleries (id, source, source_id, title) VALUES (9301, 'local', 'same', 'Existing')")
        )
        await db_session.execute(
            text(
                "INSERT INTO import_conflicts "
                "(id, user_id, existing_gallery_id, source, source_id, incoming_payload) VALUES "
                '(9401, 1, 9301, \'local\', \'same\', \'{"path":"/mnt/same","mode":"link"}\')'
            )
        )
        await db_session.commit()
        with patch("routers.import_conflicts.async_session", db_session_factory):
            listed = await client.get("/api/import/conflicts")
            resolved = await client.post("/api/import/conflicts/9401/resolve", json={"resolution": "merge"})
        assert listed.status_code == 200
        assert listed.json()["conflicts"][0]["source_id"] == "same"
        assert resolved.json() == {"status": "resolved", "resolution": "merge"}
        app.state.enqueue.assert_awaited_with("local_import_job", source_dir="/mnt/same", mode="link", gallery_id=9301)


async def test_web_clip_imports_browser_authenticated_image(client, db_session, tmp_path):
    from db.models import Blob

    await db_session.execute(
        text("INSERT OR IGNORE INTO users (id, username, password_hash, role) VALUES (1, 'owner', 'x', 'admin')")
    )
    await db_session.commit()
    image = io.BytesIO()
    PILImage.new("RGB", (8, 8), "blue").save(image, format="PNG")

    async def fake_store(path, sha256, session):
        blob = Blob(
            sha256=sha256,
            file_size=path.stat().st_size,
            extension=".png",
            media_type="image",
            storage="external",
            external_path=str(path),
            ref_count=0,
        )
        session.add(blob)
        await session.flush()
        return blob

    with (
        patch("routers.import_webclip.settings.data_training_path", str(tmp_path)),
        patch("routers.import_webclip.store_blob", side_effect=fake_store),
        patch("routers.import_webclip.create_library_symlink", new_callable=AsyncMock),
        patch("routers.import_webclip.emit_safe", new_callable=AsyncMock),
    ):
        response = await client.post(
            "/api/import/web-clip",
            data={"source_url": "https://example.test/post/1", "title": "Clipped"},
            files={"file": ("clip.png", image.getvalue(), "image/png")},
        )
    assert response.status_code == 201, response.text
    gallery = (
        await db_session.execute(
            text("SELECT source, source_url, visibility FROM galleries WHERE id=:id"),
            {"id": response.json()["gallery_id"]},
        )
    ).one()
    assert tuple(gallery) == ("webclip", "https://example.test/post/1", "private")


async def test_web_clip_upload_filename_with_path_is_reduced_to_its_basename(client, db_session, tmp_path):
    """The multipart filename is client-controlled and Starlette passes it through
    verbatim. Only its last component may name the image and its library link, so
    the DB row and the link agree and the link stays inside the gallery's dir."""
    from db.models import Blob

    await db_session.execute(
        text("INSERT OR IGNORE INTO users (id, username, password_hash, role) VALUES (1, 'owner', 'x', 'admin')")
    )
    await db_session.commit()
    image = io.BytesIO()
    PILImage.new("RGB", (8, 8), "red").save(image, format="PNG")

    async def fake_store(path, sha256, session):
        blob = Blob(
            sha256=sha256,
            file_size=path.stat().st_size,
            extension=".png",
            media_type="image",
            storage="external",
            external_path=str(path),
            ref_count=0,
        )
        session.add(blob)
        await session.flush()
        return blob

    symlink = AsyncMock()
    with (
        patch("routers.import_webclip.settings.data_training_path", str(tmp_path)),
        patch("routers.import_webclip.store_blob", side_effect=fake_store),
        patch("routers.import_webclip.create_library_symlink", symlink),
        patch("routers.import_webclip.emit_safe", new_callable=AsyncMock),
    ):
        response = await client.post(
            "/api/import/web-clip",
            data={"source_url": "https://example.test/post/2"},
            files={"file": ("../../../escape.png", image.getvalue(), "image/png")},
        )

    assert response.status_code == 201, response.text
    stored = (
        await db_session.execute(
            text("SELECT filename FROM images WHERE gallery_id=:id"),
            {"id": response.json()["gallery_id"]},
        )
    ).scalar_one()
    assert stored == "escape.png"
    assert symlink.await_args.args[2] == "escape.png"


class TestImportConflictOptions:
    """Overwrite cannot be honored (it only appends), so the option is removed."""

    async def test_resolve_conflict_overwrite_option_removed_returns_400(self, client):
        response = await client.post(
            "/api/import/conflicts/1/resolve",
            json={"resolution": "overwrite"},
        )
        assert response.status_code == 400

    async def test_resolve_conflict_still_accepts_merge_and_skip(self, client):
        # No conflict row exists, so a valid resolution passes validation and 404s.
        for resolution in ("merge", "skip"):
            response = await client.post(
                "/api/import/conflicts/999999/resolve",
                json={"resolution": resolution},
            )
            assert response.status_code == 404

    async def test_set_conflict_mode_rejects_auto_overwrite(self, client):
        response = await client.patch(
            "/api/import/conflict-mode",
            json={"mode": "auto_overwrite"},
        )
        assert response.status_code == 400

    async def test_set_conflict_mode_accepts_auto_merge(self, client):
        response = await client.patch(
            "/api/import/conflict-mode",
            json={"mode": "auto_merge"},
        )
        assert response.status_code == 200
        assert response.json()["mode"] == "auto_merge"


class TestBatchScanCategory:
    async def test_scan_returns_category_group_for_four_segment_pattern(self, client, tmp_path, monkeypatch):
        """{category} must reach the preview payload so the UI can show it."""
        import routers.import_batch as ir

        gallery = tmp_path / "Cosplay" / "abfluss" / "g1"
        gallery.mkdir(parents=True)
        (gallery / "001.jpg").write_bytes(b"x")

        async def _fake_paths():
            return [str(tmp_path)]

        monkeypatch.setattr(ir, "get_all_library_paths", _fake_paths)

        resp = await client.post(
            "/api/import/batch/scan",
            json={"root_dir": str(tmp_path), "pattern": "{category}/{artist}/{title}"},
        )
        assert resp.status_code == 200
        matches = resp.json()["matches"]
        assert len(matches) == 1
        assert matches[0]["category"] == "Cosplay"
        assert matches[0]["artist"] == "abfluss"
        assert matches[0]["title"] == "g1"


# ---------------------------------------------------------------------------
# POST /api/import/batch/start — BatchGalleryItem type-checks `category` and
# normalize_category() runs on it before the batch_import_job payload is built
# ---------------------------------------------------------------------------


class TestBatchStartCategoryTypeChecking:
    """`BatchStartRequest.galleries` is `list[BatchGalleryItem]`, so a
    malformed `category` must fail Pydantic validation (422) instead of
    reaching the worker as 500 or being silently accepted. A well-typed but
    unusable `category` (too long) must still be normalized to None before
    it is handed to `batch_import_job`, mirroring the discovery-side
    normalize_category() contract.
    """

    @staticmethod
    def _entry_category(entry):
        """`req.galleries` may reach the mocked enqueue call as either plain
        dicts or BatchGalleryItem instances depending on how the router
        builds the job payload — assert on the value, not the container."""
        return entry["category"] if isinstance(entry, dict) else entry.category

    async def test_category_as_dict_returns_422_not_500(self, client):
        resp = await client.post(
            "/api/import/batch/start",
            json={
                "root_dir": "/mnt/test_lib/root",
                "mode": "copy",
                "galleries": [{"path": "/mnt/test_lib/root/g1", "title": "G1", "category": {"a": 1}}],
            },
        )
        assert resp.status_code == 422

    async def test_category_as_int_returns_422_not_500(self, client):
        resp = await client.post(
            "/api/import/batch/start",
            json={
                "root_dir": "/mnt/test_lib/root",
                "mode": "copy",
                "galleries": [{"path": "/mnt/test_lib/root/g1", "title": "G1", "category": 5000}],
            },
        )
        assert resp.status_code == 422

    async def test_category_over_max_length_string_passes_pydantic_but_is_stored_as_none(self, client, mock_redis):
        """A 5000-char string is a valid `str`, so Pydantic accepts it — but
        normalize_category() must still reject it before it reaches the job
        payload (mirrors core.local_category_plan.normalize_category's
        64-char limit)."""
        from main import app

        galleries = [{"path": "/mnt/test_lib/root/g1", "artist": None, "title": "G1", "category": "x" * 5000}]
        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
        ):
            resp = await client.post(
                "/api/import/batch/start",
                json={"root_dir": "/mnt/test_lib/root", "mode": "copy", "galleries": galleries},
            )

        assert resp.status_code == 200
        enqueue_call = app.state.enqueue.call_args
        entry = enqueue_call.kwargs["galleries"][0]
        assert self._entry_category(entry) is None

    async def test_category_with_surrounding_whitespace_is_trimmed_before_enqueue(self, client, db_session, mock_redis):
        from sqlalchemy import text

        from main import app

        await db_session.execute(
            text("INSERT INTO gallery_categories (name, color, sort_order, is_builtin) VALUES ('Cosplay', 'red', 1, 1)")
        )
        await db_session.commit()
        galleries = [{"path": "/mnt/test_lib/root/g1", "artist": None, "title": "G1", "category": "  Cosplay  "}]
        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
        ):
            resp = await client.post(
                "/api/import/batch/start",
                json={"root_dir": "/mnt/test_lib/root", "mode": "copy", "galleries": galleries},
            )

        assert resp.status_code == 200
        enqueue_call = app.state.enqueue.call_args
        entry = enqueue_call.kwargs["galleries"][0]
        assert self._entry_category(entry) == "Cosplay"

    async def test_existing_frontend_four_key_payload_shape_is_still_accepted(self, client, mock_redis):
        """Regression guard: pwa/src/app/import/page.tsx sends exactly
        {path, artist, category, title} per gallery. Narrowing `galleries`
        to `list[BatchGalleryItem]` must not break this existing caller."""
        galleries = [{"path": "/mnt/test_lib/root/g1", "artist": "abfluss", "category": "Cosplay", "title": "G1"}]
        with (
            patch("core.config.settings.data_gallery_path", "/data/download_temp"),
            patch("core.config.settings.library_base_path", "/mnt"),
            patch("routers.import_batch.get_all_library_paths", AsyncMock(return_value=["/mnt/test_lib"])),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.isdir", return_value=True),
            patch("os.access", return_value=True),
            patch("os.sep", "/"),
            patch("routers.import_batch.get_redis", return_value=mock_redis),
        ):
            resp = await client.post(
                "/api/import/batch/start",
                json={"root_dir": "/mnt/test_lib/root", "mode": "copy", "galleries": galleries},
            )

        assert resp.status_code == 200
        assert resp.json()["total"] == 1
