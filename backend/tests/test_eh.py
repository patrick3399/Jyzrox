"""
Tests for E-Hentai proxy endpoints (/api/eh/*).

External EH network calls are mocked via unittest.mock.patch on
_make_client and services.cache helpers.  The `client` fixture (from
conftest) already patches routers.eh.async_session to the SQLite test
engine, so blocked-tag filtering is fully testable with DB data.

Auth requirement for every endpoint is verified with `unauthed_client`.
"""

import json
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy import text

# ---------------------------------------------------------------------------
# Shared fake results
# ---------------------------------------------------------------------------

_FAKE_GALLERY_META = {
    "gid": 12345,
    "token": "abcdef",
    "title": "Test Gallery",
    "title_jpn": "テストギャラリー",
    "category": "Doujinshi",
    "pages": 30,
    "rating": 4.5,
    "tags": ["artist:test_artist", "language:english"],
    "thumb": "https://ehgt.org/thumb/001.jpg",
    "uploader": "tester",
    "posted": "2024-01-01T00:00:00",
}

_FAKE_SEARCH_RESULT = {
    "galleries": [
        {
            "gid": 11111,
            "token": "aaa",
            "title": "Search Result 1",
            "tags": ["general:blue_hair"],
            "thumb": "https://ehgt.org/thumb/a.jpg",
        },
        {
            "gid": 22222,
            "token": "bbb",
            "title": "Search Result 2",
            "tags": ["general:red_eyes"],
            "thumb": "https://ehgt.org/thumb/b.jpg",
        },
    ],
    "total": 2,
    "page": 0,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _insert_user(db_session, user_id=1):
    """Insert a test user so FK constraints on blocked_tags can reference it."""
    await db_session.execute(
        text("INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (:id, 'testuser', 'x')"),
        {"id": user_id},
    )
    await db_session.commit()


async def _insert_blocked_tag(db_session, namespace, name, user_id=1):
    await db_session.execute(
        text("INSERT OR IGNORE INTO blocked_tags (user_id, namespace, name) VALUES (:uid, :ns, :n)"),
        {"uid": user_id, "ns": namespace, "n": name},
    )
    await db_session.commit()


def _make_eh_client_mock(search_result=None, gallery_meta=None, comments=None):
    """Return an async context-manager mock for EhClient."""
    mock = AsyncMock()
    mock.search = AsyncMock(return_value=search_result or _FAKE_SEARCH_RESULT)
    mock.image_search = AsyncMock(return_value=search_result or _FAKE_SEARCH_RESULT)
    mock.get_gallery_metadata = AsyncMock(return_value=gallery_meta or _FAKE_GALLERY_META)
    mock.get_comments = AsyncMock(return_value=comments or [])
    mock.get_popular = AsyncMock(return_value={"galleries": [], "total": 0})
    mock.get_toplist = AsyncMock(return_value={"galleries": [], "total": 0})
    mock.get_previews = AsyncMock(return_value={1: "https://ehgt.org/p/001.jpg"})
    mock.get_image_tokens = AsyncMock(return_value=({"1": "pt_abc"}, {1: "https://ehgt.org/p/001.jpg"}))
    mock.get_favorites = AsyncMock(return_value={"galleries": [], "total": 0})
    mock.get_favorite_state = AsyncMock(return_value={"is_favorited": True, "category": 2, "note": "Keep"})
    mock.add_favorite = AsyncMock(return_value=None)
    mock.remove_favorite = AsyncMock(return_value=None)
    mock.__aenter__ = AsyncMock(return_value=mock)
    mock.__aexit__ = AsyncMock(return_value=None)
    return mock


class TestEhBrowseStatus:
    """GET /api/eh/browse-status"""

    async def test_returns_batched_download_progress_and_favorite_state(self, client, db_session):
        await _insert_user(db_session)
        await db_session.execute(
            text(
                "INSERT INTO galleries "
                "(id, source, source_id, title, pages, download_status, tags_array) "
                "VALUES (501, 'ehentai', '11111', 'Downloaded EH', 30, 'complete', '[]')"
            )
        )
        await db_session.execute(text("INSERT INTO read_progress (user_id, gallery_id, last_page) VALUES (1, 501, 12)"))
        await db_session.execute(text("INSERT INTO user_favorites (user_id, gallery_id) VALUES (1, 501)"))
        await db_session.commit()

        resp = await client.get("/api/eh/browse-status", params={"gids": "11111,22222"})

        assert resp.status_code == 200
        assert resp.json() == {
            "statuses": {
                "11111": {
                    "gallery_id": 501,
                    "download_status": "complete",
                    "downloaded": True,
                    "last_page": 12,
                    "is_local_favorite": True,
                }
            }
        }

    async def test_rejects_non_numeric_ids(self, client):
        resp = await client.get("/api/eh/browse-status", params={"gids": "11111,nope"})
        assert resp.status_code == 422


class TestEhFavoriteState:
    async def test_returns_authenticated_cloud_state(self, client):
        eh_mock = _make_eh_client_mock()
        with (
            patch("plugins.builtin.ehentai._browse_proxy_favorites._make_client", return_value=eh_mock),
            patch(
                "plugins.builtin.ehentai._browse_proxy_favorites.get_credential",
                new_callable=AsyncMock,
                return_value='{"ipb_member_id":"1","ipb_pass_hash":"hash"}',
            ),
        ):
            resp = await client.get("/api/eh/favorites/12345/abcdef")

        assert resp.status_code == 200
        assert resp.json() == {"is_favorited": True, "category": 2, "note": "Keep"}
        eh_mock.get_favorite_state.assert_awaited_once_with(12345, "abcdef")


class TestEhImageSearch:
    async def test_accepts_original_jpeg_upload(self, client):
        eh_mock = _make_eh_client_mock()
        jpeg = b"\xff\xd8\xff" + b"original"
        with (
            patch("plugins.builtin.ehentai._browse_search._make_client", return_value=eh_mock),
            patch(
                "plugins.builtin.ehentai._browse_search._get_blocked_tags",
                new_callable=AsyncMock,
                return_value=set(),
            ),
        ):
            resp = await client.post(
                "/api/eh/image-search",
                files={"image": ("source.jpg", jpeg, "image/jpeg")},
                data={"similar": "true", "covers": "true", "expunged": "false"},
            )

        assert resp.status_code == 200
        eh_mock.image_search.assert_awaited_once_with(
            jpeg,
            "source.jpg",
            similar=True,
            covers=True,
            expunged=False,
        )

    async def test_rejects_non_jpeg_upload(self, client):
        resp = await client.post(
            "/api/eh/image-search",
            files={"image": ("source.png", b"\x89PNG\r\n\x1a\n", "image/png")},
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


class TestEhSearch:
    """GET /api/eh/search"""

    async def test_search_returns_results(self, client):
        """Should return search results from EH client."""
        eh_mock = _make_eh_client_mock()

        with (
            patch("plugins.builtin.ehentai._browse_search._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_json", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/search", params={"q": "blue hair"})

        assert resp.status_code == 200
        data = resp.json()
        assert "galleries" in data
        assert len(data["galleries"]) == 2

    async def test_search_returns_cached_result(self, client):
        """Should return cached result when cache key exists."""
        cached = _FAKE_SEARCH_RESULT.copy()

        with patch("services.cache.get_json", new_callable=AsyncMock, return_value=cached):
            resp = await client.get("/api/eh/search", params={"q": "cached query"})

        assert resp.status_code == 200
        data = resp.json()
        assert data["galleries"][0]["gid"] == 11111

    async def test_search_filters_blocked_tags(self, client, db_session):
        """Blocked tags should filter out galleries whose tags match."""
        await _insert_user(db_session)
        await _insert_blocked_tag(db_session, "general", "blue_hair")

        eh_mock = _make_eh_client_mock()

        with (
            patch("plugins.builtin.ehentai._browse_search._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_json", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/search", params={"q": "test"})

        assert resp.status_code == 200
        data = resp.json()
        # The gallery tagged "general:blue_hair" should be filtered out
        for gallery in data["galleries"]:
            assert "general:blue_hair" not in gallery.get("tags", [])

    async def test_search_with_language_filter(self, client):
        """Language filter should be prepended to the effective query."""
        eh_mock = _make_eh_client_mock()

        with (
            patch("plugins.builtin.ehentai._browse_search._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_json", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/search", params={"q": "test", "language": "japanese"})

        assert resp.status_code == 200
        assert "galleries" in resp.json()

    async def test_search_permission_error_returns_403(self, client):
        """Sad Panda / 509 PermissionError should return 403."""
        eh_mock = _make_eh_client_mock()
        eh_mock.search = AsyncMock(side_effect=PermissionError("Sad Panda"))

        with (
            patch("plugins.builtin.ehentai._browse_search._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("plugins.builtin.ehentai._browse_search.push_system_alert", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/search")

        assert resp.status_code == 403

    async def test_search_value_error_returns_503(self, client):
        """Scraping failure (ValueError) should return 503."""
        eh_mock = _make_eh_client_mock()
        eh_mock.search = AsyncMock(side_effect=ValueError("scrape failed"))

        with (
            patch("plugins.builtin.ehentai._browse_search._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
        ):
            resp = await client.get("/api/eh/search")

        assert resp.status_code == 503

    async def test_search_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/eh/search")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Gallery metadata
# ---------------------------------------------------------------------------


class TestEhGalleryMetadata:
    """GET /api/eh/gallery/{gid}/{token}"""

    async def test_get_gallery_returns_metadata(self, client):
        """Should return gallery metadata from EH client."""
        eh_mock = _make_eh_client_mock()

        with (
            patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=eh_mock),
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_gallery_cache", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/gallery/12345/abcdef")

        assert resp.status_code == 200
        data = resp.json()
        assert data["gid"] == 12345
        assert data["title"] == "Test Gallery"
        assert data["pages"] == 30

    async def test_get_gallery_returns_from_cache(self, client):
        """Cached gallery metadata should be returned without calling EH client."""
        cached = _FAKE_GALLERY_META.copy()

        with patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=cached):
            resp = await client.get("/api/eh/gallery/12345/abcdef")

        assert resp.status_code == 200
        assert resp.json()["gid"] == 12345

    async def test_get_gallery_sad_panda_returns_403(self, client):
        """Sad Panda PermissionError on gallery fetch should return 403."""
        eh_mock = _make_eh_client_mock()
        eh_mock.get_gallery_metadata = AsyncMock(side_effect=PermissionError("Sad Panda"))

        with (
            patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=eh_mock),
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=None),
            patch("plugins.builtin.ehentai._browse_gallery.push_system_alert", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/gallery/99/badtoken")

        assert resp.status_code == 403

    async def test_get_gallery_value_error_returns_503(self, client):
        """ValueError during gallery fetch should return 503."""
        eh_mock = _make_eh_client_mock()
        eh_mock.get_gallery_metadata = AsyncMock(side_effect=ValueError("parse failed"))

        with (
            patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=eh_mock),
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=None),
        ):
            resp = await client.get("/api/eh/gallery/99/badtoken")

        assert resp.status_code == 503

    async def test_get_gallery_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/eh/gallery/12345/abcdef")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Gallery comments
# ---------------------------------------------------------------------------


class TestEhGalleryComments:
    """GET /api/eh/gallery/{gid}/{token}/comments"""

    async def test_get_comments_returns_list(self, client):
        """Should return comment list from EH client."""
        fake_comments = [{"poster": "user1", "body": "great gallery!"}]
        eh_mock = _make_eh_client_mock(comments=fake_comments)

        with (
            patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_json", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/gallery/12345/abcdef/comments")

        assert resp.status_code == 200
        data = resp.json()
        assert data["gid"] == 12345
        assert data["comments"] == fake_comments

    async def test_get_comments_from_cache(self, client):
        """Cached comments should be returned without calling EH."""
        cached_comments = [{"poster": "cached_user", "body": "cached comment"}]

        with patch("services.cache.get_json", new_callable=AsyncMock, return_value=cached_comments):
            resp = await client.get("/api/eh/gallery/12345/abcdef/comments")

        assert resp.status_code == 200
        assert resp.json()["comments"] == cached_comments

    async def test_get_comments_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/eh/gallery/12345/abcdef/comments")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Popular / Toplists
# ---------------------------------------------------------------------------


class TestEhPopularAndToplist:
    """GET /api/eh/popular and GET /api/eh/toplists"""

    async def test_get_popular_returns_results(self, client):
        """Should return popular galleries list."""
        fake_popular = {"galleries": [{"gid": 9999, "tags": [], "title": "Popular One"}], "total": 1}
        eh_mock = _make_eh_client_mock()
        eh_mock.get_popular = AsyncMock(return_value=fake_popular)

        with (
            patch("plugins.builtin.ehentai._browse_listing._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_json", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/popular")

        assert resp.status_code == 200
        data = resp.json()
        assert "galleries" in data
        assert data["galleries"][0]["gid"] == 9999

    async def test_get_popular_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/eh/popular")
        assert resp.status_code == 401

    async def test_get_toplist_valid_tl(self, client):
        """Valid tl values should return toplist galleries."""
        eh_mock = _make_eh_client_mock()
        eh_mock.get_toplist = AsyncMock(return_value={"galleries": [], "total": 0})

        with (
            patch("plugins.builtin.ehentai._browse_listing._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_json", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/toplists", params={"tl": 11})

        assert resp.status_code == 200

    async def test_get_toplist_invalid_tl_returns_400(self, client):
        """Invalid tl value (not in {11,12,13,15}) should return 400."""
        resp = await client.get("/api/eh/toplists", params={"tl": 99})
        assert resp.status_code == 400
        assert "Invalid tl" in resp.json()["detail"]

    async def test_get_toplist_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/eh/toplists")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Thumb proxy
# ---------------------------------------------------------------------------


class TestEhThumbProxy:
    """GET /api/eh/thumb-proxy"""

    async def test_thumb_proxy_disallows_non_eh_domain(self, client):
        """Requests to non-allowed domains should return 403."""
        resp = await client.get(
            "/api/eh/thumb-proxy",
            params={"url": "https://evil.example.com/image.jpg"},
        )
        assert resp.status_code == 403

    async def test_thumb_proxy_invalid_scheme_returns_400(self, client):
        """Non-http(s) URL scheme should return 400."""
        resp = await client.get(
            "/api/eh/thumb-proxy",
            params={"url": "ftp://ehgt.org/image.jpg"},
        )
        assert resp.status_code == 400

    async def test_thumb_proxy_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get(
            "/api/eh/thumb-proxy",
            params={"url": "https://ehgt.org/test.jpg"},
        )
        assert resp.status_code == 401

    async def test_thumb_proxy_cache_hit_does_not_consume_rate_limit(self, client, mock_redis):
        """A Redis cache hit makes no outbound CDN call, so it must not spend quota.

        The per-user limit exists to bound outbound traffic to the EH CDN. Charging
        cached thumbnails against it made a browse page of 50 tiles exhaust a 120/min
        budget in under three pages even when every tile was already cached.
        """
        mock_redis.get = AsyncMock(return_value=b"cached-thumb-bytes")

        with (
            # LAN clients bypass the limiter outright; the bug only bites public ones.
            patch("plugins.builtin.ehentai._browse_thumb._is_private", return_value=False),
            patch("plugins.builtin.ehentai._browse_thumb.check_rate_limit", new_callable=AsyncMock) as rate_limit,
        ):
            resp = await client.get(
                "/api/eh/thumb-proxy",
                params={"url": "https://ehgt.org/cached.jpg"},
            )

        assert resp.status_code == 200
        assert resp.content == b"cached-thumb-bytes"
        rate_limit.assert_not_called()

    async def test_thumb_proxy_cache_miss_still_consumes_rate_limit(self, client, mock_redis):
        """A cache miss does hit the CDN, so the per-user limit must still apply."""
        mock_redis.get = AsyncMock(return_value=None)

        with (
            patch("plugins.builtin.ehentai._browse_thumb._is_private", return_value=False),
            patch("plugins.builtin.ehentai._browse_thumb.check_rate_limit", new_callable=AsyncMock) as rate_limit,
            patch("plugins.builtin.ehentai._browse_thumb.httpx.AsyncClient") as http_client,
        ):
            http_client.return_value.__aenter__.return_value.get = AsyncMock(side_effect=httpx.HTTPError("boom"))
            resp = await client.get(
                "/api/eh/thumb-proxy",
                params={"url": "https://ehgt.org/uncached.jpg"},
            )

        assert resp.status_code == 502
        rate_limit.assert_awaited_once()
        # The limit must be keyed per user and bound the outbound call, not the request.
        key = rate_limit.await_args.args[0]
        assert key.startswith("img_proxy:eh_thumb:")

    async def test_thumb_proxy_returns_the_image_when_redis_rejects_the_cache_write(self, client, mock_redis):
        """Incident 2026-10-10: Redis at maxmemory turned every fetched thumbnail into a 500.

        The CDN fetch had already succeeded; only storing the bytes failed.
        """
        from redis.exceptions import OutOfMemoryError

        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock(
            side_effect=OutOfMemoryError("command not allowed when used memory > 'maxmemory'.")
        )
        upstream = MagicMock()
        upstream.content = b"\xff\xd8\xffthumb-bytes"
        upstream.headers = {"content-type": "image/jpeg"}
        upstream.raise_for_status = MagicMock()

        with (
            patch("plugins.builtin.ehentai._browse_thumb._is_private", return_value=True),
            patch("plugins.builtin.ehentai._browse_thumb.httpx.AsyncClient") as http_client,
        ):
            http_client.return_value.__aenter__.return_value.get = AsyncMock(return_value=upstream)
            resp = await client.get(
                "/api/eh/thumb-proxy",
                params={"url": "https://ehgt.org/t/uncached.jpg"},
            )

        assert resp.status_code == 200
        assert resp.content == b"\xff\xd8\xffthumb-bytes"
        mock_redis.setex.assert_awaited_once()

    async def test_thumb_proxy_rejects_bad_domain_before_touching_rate_limit(self, client):
        """SSRF validation stays ahead of the limiter so bad URLs cost no quota."""
        with (
            patch("plugins.builtin.ehentai._browse_thumb._is_private", return_value=False),
            patch("plugins.builtin.ehentai._browse_thumb.check_rate_limit", new_callable=AsyncMock) as rate_limit,
        ):
            resp = await client.get(
                "/api/eh/thumb-proxy",
                params={"url": "https://evil.example.com/image.jpg"},
            )

        assert resp.status_code == 403
        rate_limit.assert_not_called()

    @staticmethod
    def _upstream(requests: list, content: bytes, content_type: str):
        """httpx.AsyncClient factory answering every request, recording what was sent."""
        real_client = httpx.AsyncClient

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, content=content, headers={"content-type": content_type})

        def factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return real_client(*args, **kwargs)

        return factory

    @pytest.mark.parametrize(
        "url",
        ["http://node.hath.network:8080/c2/x.webp", "https://ehgt.org/t/x.webp", "https://e-hentai.org/t/x.webp"],
    )
    async def test_thumb_proxy_never_sends_eh_cookies_to_image_hosts(self, client, mock_redis, url):
        """H@H nodes are run by volunteers: the account session must not reach them."""
        mock_redis.get = AsyncMock(return_value=None)
        requests: list[httpx.Request] = []
        cookies = json.dumps({"ipb_member_id": "1", "ipb_pass_hash": "secret"})

        with (
            # create=True: the module must not even import it, but a regression would.
            patch(
                "plugins.builtin.ehentai._browse_thumb.get_credential",
                new_callable=AsyncMock,
                return_value=cookies,
                create=True,
            ),
            patch(
                "plugins.builtin.ehentai._browse_thumb.httpx.AsyncClient",
                self._upstream(requests, b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
            ),
        ):
            resp = await client.get("/api/eh/thumb-proxy", params={"url": url})

        assert resp.status_code == 200
        assert len(requests) == 1
        assert "cookie" not in requests[0].headers

    @pytest.mark.parametrize("content_type", ["text/html", "image/jpeg", "image/svg+xml"])
    async def test_thumb_proxy_non_raster_upstream_is_rejected_and_not_cached(self, client, mock_redis, content_type):
        """An upstream page must never be served from our origin, whatever type it claims."""
        mock_redis.get = AsyncMock(return_value=None)

        with (
            patch(
                "plugins.builtin.ehentai._browse_thumb.httpx.AsyncClient",
                self._upstream([], b"<html><script>alert(1)</script></html>", content_type),
            ),
        ):
            resp = await client.get("/api/eh/thumb-proxy", params={"url": "https://node.hath.network/x"})

        assert resp.status_code == 502
        mock_redis.setex.assert_not_called()

    async def test_thumb_proxy_mislabelled_image_is_served_with_its_real_type(self, client, mock_redis):
        """The type comes from the bytes, not from the upstream header."""
        mock_redis.get = AsyncMock(return_value=None)

        with (
            patch(
                "plugins.builtin.ehentai._browse_thumb.httpx.AsyncClient",
                self._upstream([], b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, "text/html"),
            ),
        ):
            resp = await client.get("/api/eh/thumb-proxy", params={"url": "https://ehgt.org/x"})

        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"


# ===========================================================================
# EhClient unit tests — direct service layer, no HTTP server involved.
# Each test instantiates EhClient, replaces its internal _http / _img_http
# with MagicMock/AsyncMock objects, and exercises the actual parsing logic.
# ===========================================================================


def _make_http_response(
    status_code: int = 200,
    text: str = "",
    content: bytes = b"",
    headers: dict | None = None,
) -> MagicMock:
    """Build a minimal mock that looks like an httpx.Response."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.content = content
    resp.headers = headers or {}
    # raise_for_status: no-op by default; raise on 4xx/5xx if requested
    if status_code >= 400:
        import httpx

        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {status_code}",
            request=MagicMock(),
            response=resp,
        )
    else:
        resp.raise_for_status = MagicMock(return_value=None)
    return resp


def _build_eh_client(cookies: dict | None = None, use_ex: bool = False):
    """Return an EhClient with its internal HTTP clients pre-attached as mocks."""
    from services.eh_client import EhClient

    client = EhClient(cookies or {}, use_ex=use_ex)
    client._cookies = {**(cookies or {}), "nw": "1"}
    client._http = AsyncMock()
    client._img_http = AsyncMock()
    return client


def _http_mock(client: Any) -> AsyncMock:
    """Return the HTTP mock attached by _build_eh_client()."""
    assert client._http is not None
    return cast(AsyncMock, client._http)


def _image_http_mock(client: Any) -> AsyncMock:
    """Return the image HTTP mock attached by _build_eh_client()."""
    assert client._img_http is not None
    return cast(AsyncMock, client._img_http)


# ---------------------------------------------------------------------------
# TestGalleryMetadataParsing
# ---------------------------------------------------------------------------


class TestGalleryMetadataParsing:
    """Unit tests for EhClient.get_gallery_metadata / _gdata / _parse_gmetadata."""

    async def test_parse_gmetadata_full_fields(self):
        """_parse_gmetadata should map every API field to the internal dict."""
        from services.eh_client import _parse_gmetadata

        raw = {
            "gid": "99999",
            "token": "abc1234567",
            "title": "My Gallery",
            "title_jpn": "マイギャラリー",
            "category": "Manga",
            "thumb": "https://ehgt.org/t/00/001.jpg",
            "uploader": "painter",
            "posted": "1700000000",
            "filecount": "42",
            "rating": "4.75",
            "tags": ["artist:painter", "language:japanese"],
            "expunged": False,
        }
        result = _parse_gmetadata(raw)

        assert result["gid"] == 99999
        assert result["token"] == "abc1234567"
        assert result["title"] == "My Gallery"
        assert result["title_jpn"] == "マイギャラリー"
        assert result["category"] == "Manga"
        assert result["pages"] == 42
        assert result["rating"] == 4.75
        assert result["uploader"] == "painter"
        assert result["tags"] == ["artist:painter", "language:japanese"]
        assert result["expunged"] is False
        assert result["posted_at"] == 1700000000

    async def test_parse_gmetadata_missing_optional_fields(self):
        """_parse_gmetadata should use safe defaults for missing optional fields."""
        from services.eh_client import _parse_gmetadata

        raw = {"gid": "1", "token": "tok"}
        result = _parse_gmetadata(raw)

        assert result["title"] == ""
        assert result["title_jpn"] == ""
        assert result["category"] == ""
        assert result["pages"] == 0
        assert result["rating"] == 0.0
        assert result["tags"] == []
        assert result["expunged"] is False

    async def test_get_gallery_metadata_returns_parsed_dict(self):
        """get_gallery_metadata should return a parsed dict for a valid gallery."""
        client = _build_eh_client()

        api_response = {
            "gmetadata": [
                {
                    "gid": "12345",
                    "token": "abcdef1234",
                    "title": "Test Gallery",
                    "title_jpn": "",
                    "category": "Doujinshi",
                    "thumb": "https://ehgt.org/t.jpg",
                    "uploader": "uploader1",
                    "posted": "1609459200",
                    "filecount": "30",
                    "rating": "4.5",
                    "tags": ["artist:test_artist"],
                    "expunged": False,
                }
            ]
        }
        _http_mock(client).post = AsyncMock(return_value=_make_http_response(200, text="", content=b""))
        _http_mock(client).post.return_value.json = MagicMock(return_value=api_response)

        result = await client.get_gallery_metadata(12345, "abcdef1234")

        assert result["gid"] == 12345
        assert result["title"] == "Test Gallery"
        assert result["pages"] == 30

    async def test_get_gallery_metadata_raises_on_expunged(self):
        """get_gallery_metadata should raise ValueError when gallery is expunged."""
        import pytest

        client = _build_eh_client()

        api_response = {
            "gmetadata": [
                {
                    "gid": "777",
                    "token": "expungedtok",
                    "title": "Gone",
                    "title_jpn": "",
                    "category": "Manga",
                    "thumb": "",
                    "uploader": "",
                    "posted": "0",
                    "filecount": "0",
                    "rating": "0",
                    "tags": [],
                    "expunged": True,
                }
            ]
        }
        _http_mock(client).post = AsyncMock(return_value=_make_http_response(200))
        _http_mock(client).post.return_value.json = MagicMock(return_value=api_response)

        with pytest.raises(ValueError, match="expunged"):
            await client.get_gallery_metadata(777, "expungedtok")

    async def test_get_gallery_metadata_raises_on_not_found(self):
        """get_gallery_metadata should raise ValueError when gmetadata is empty."""
        import pytest

        client = _build_eh_client()

        api_response = {"gmetadata": []}
        _http_mock(client).post = AsyncMock(return_value=_make_http_response(200))
        _http_mock(client).post.return_value.json = MagicMock(return_value=api_response)

        with pytest.raises(ValueError, match="not found"):
            await client.get_gallery_metadata(9999, "notfound123")


# ---------------------------------------------------------------------------
# TestImageTokenParsing
# ---------------------------------------------------------------------------


class TestImageTokenParsing:
    """Unit tests for EhClient._parse_detail_html and get_image_tokens."""

    async def test_parse_detail_html_extracts_ptokens(self):
        """_parse_detail_html should extract pToken → page number mapping."""
        from services.eh_client import EhClient

        # Minimal HTML fragment containing two /s/ preview links
        html = """
        <div>
          <a href="/s/aabbcc1122/54321-1"><div style="width:100px;height:140px;background:transparent url(https://ehgt.org/p/001.jpg) 0px 0 no-repeat"></div></a>
          <a href="/s/ddeeff3344/54321-2"><div style="width:100px;height:140px;background:transparent url(https://ehgt.org/p/002.jpg) -100px 0 no-repeat"></div></a>
        </div>
        """
        client = EhClient.__new__(EhClient)
        token_map, _ = client._parse_detail_html(html)

        assert token_map[1] == "aabbcc1122"
        assert token_map[2] == "ddeeff3344"

    async def test_get_image_tokens_single_detail_page(self):
        """get_image_tokens with ≤20 pages should make exactly one HTTP request."""
        client = _build_eh_client()

        html = "\n".join(
            f'<a href="/s/{i:010x}/99999-{i}"><div style="width:100px;height:140px;background:transparent url(https://ehgt.org/p/{i:03d}.jpg) 0px 0 no-repeat"></div></a>'
            for i in range(1, 6)
        )
        _http_mock(client).get = AsyncMock(return_value=_make_http_response(200, text=html))

        token_map, preview_map = await client.get_image_tokens(99999, "tok9999abcd", 5)

        assert _http_mock(client).get.call_count == 1
        assert len(token_map) == 5

    async def test_get_image_tokens_multiple_detail_pages(self):
        """get_image_tokens with 21 pages should make two HTTP requests."""
        client = _build_eh_client()

        # 21 pages → requires detail pages p=0 and p=1
        html_p0 = "\n".join(
            f'<a href="/s/{i:010x}/11111-{i}"><div style="width:100px;height:140px;background:transparent url(https://ehgt.org/p/{i:03d}.jpg) 0px 0 no-repeat"></div></a>'
            for i in range(1, 21)
        )
        html_p1 = '<a href="/s/0000000015/11111-21"><div style="width:100px;height:140px;background:transparent url(https://ehgt.org/p/021.jpg) 0px 0 no-repeat"></div></a>'

        _http_mock(client).get = AsyncMock(
            side_effect=[
                _make_http_response(200, text=html_p0),
                _make_http_response(200, text=html_p1),
            ]
        )

        with patch("asyncio.sleep", new_callable=AsyncMock):
            token_map, _ = await client.get_image_tokens(11111, "tok1111abcd", 21)

        assert _http_mock(client).get.call_count == 2
        assert 21 in token_map

    async def test_get_image_tokens_empty_gallery(self):
        """get_image_tokens with total_pages=0 should return empty maps immediately."""
        client = _build_eh_client()

        token_map, preview_map = await client.get_image_tokens(22222, "emptytok123", 0)

        _http_mock(client).get.assert_not_called()
        assert token_map == {}
        assert preview_map == {}

    async def test_parse_detail_html_malformed_html_returns_empty(self):
        """_parse_detail_html on garbage HTML should return empty maps without raising."""
        from services.eh_client import EhClient

        client = EhClient.__new__(EhClient)
        token_map, preview_map = client._parse_detail_html("<html><body>no previews here at all</body></html>")

        assert token_map == {}
        assert preview_map == {}


# ---------------------------------------------------------------------------
# TestRateLimitDetection
# ---------------------------------------------------------------------------


class TestRateLimitDetection:
    """Unit tests for EhClient._check_auth (509 / Sad Panda / access denied)."""

    async def test_check_auth_raises_on_509_gif(self):
        """_check_auth should raise PermissionError when HTML contains /509.gif."""
        import pytest

        from services.eh_client import EhClient

        client = EhClient.__new__(EhClient)
        with pytest.raises(PermissionError, match="509"):
            client._check_auth(
                '<html><img src="/509.gif"></html>',
                _make_http_response(200, text="<html><img src='/509.gif'></html>"),
            )

    async def test_check_auth_raises_on_sad_panda(self):
        """_check_auth should raise PermissionError for tiny non-HTML response (Sad Panda)."""
        import pytest

        from services.eh_client import EhClient

        client = EhClient.__new__(EhClient)
        # ExHentai returns a very short non-HTML body for unauthenticated users
        tiny_body = "no html here"
        resp = _make_http_response(200, text=tiny_body)
        with pytest.raises(PermissionError, match="Sad Panda"):
            client._check_auth(tiny_body, resp)

    async def test_check_auth_passes_for_normal_response(self):
        """_check_auth should not raise for a normal gallery HTML page."""
        from services.eh_client import EhClient

        client = EhClient.__new__(EhClient)
        normal_html = (
            "<html><head><title>E-Hentai Galleries</title></head>"
            "<body><div class='gm'>Gallery content here</div></body></html>"
        )
        resp = _make_http_response(200, text=normal_html)
        # Should complete without raising
        client._check_auth(normal_html, resp)


# ---------------------------------------------------------------------------
# TestCookieHandling
# ---------------------------------------------------------------------------


class TestCookieHandling:
    """Unit tests for EhClient cookie initialisation and check_cookies."""

    async def test_cookies_injected_with_nw_1(self):
        """__aenter__ should populate self._cookies with user cookies + nw=1."""
        from services.eh_client import EhClient

        user_cookies = {"ipb_member_id": "123456", "ipb_pass_hash": "abcdef"}
        client = EhClient(user_cookies)

        await client.__aenter__()
        try:
            assert client._cookies.get("nw") == "1"
            assert client._cookies.get("ipb_member_id") == "123456"
            assert client._cookies.get("ipb_pass_hash") == "abcdef"
        finally:
            await client.__aexit__(None, None, None)

    async def test_check_cookies_returns_true_when_credits_present(self):
        """check_cookies should return True if 'Credits' appears in home.php."""
        client = _build_eh_client({"ipb_member_id": "123456", "ipb_pass_hash": "abcdef"}, use_ex=True)
        _http_mock(client).get = AsyncMock(
            return_value=_make_http_response(200, text="<html>1,234 Credits available</html>")
        )

        result = await client.check_cookies()

        assert result is True
        headers = _http_mock(client).get.call_args.kwargs["headers"]
        assert "ipb_member_id=123456" in headers["Cookie"]
        assert "ipb_pass_hash=abcdef" in headers["Cookie"]
        assert "nw=1" in headers["Cookie"]

    async def test_check_cookies_returns_false_on_network_error(self):
        """check_cookies should return False when the HTTP request raises."""
        import httpx

        client = _build_eh_client()
        _http_mock(client).get = AsyncMock(side_effect=httpx.TimeoutException("timed out"))

        result = await client.check_cookies()

        assert result is False

    async def test_shared_client_cookie_jar_is_cleared_after_response_set_cookie(self):
        """Set-Cookie from ExHentai must not persist in the shared client jar."""
        import httpx

        from services.eh_client import EhClient

        seen_cookie_headers: list[str | None] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_cookie_headers.append(request.headers.get("cookie"))
            return httpx.Response(
                200,
                headers={"set-cookie": "igneous=server-value; Path=/"},
                text="<html>1,234 Credits</html>",
            )

        client = EhClient({"ipb_member_id": "123456", "ipb_pass_hash": "abcdef"}, use_ex=True)
        client._cookies = {**client.cookies, "nw": "1"}
        client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)

        try:
            resp = await client._http_get("https://exhentai.org/home.php")
        finally:
            await _http_mock(client).aclose()

        assert resp.status_code == 200
        assert seen_cookie_headers == ["ipb_member_id=123456; ipb_pass_hash=abcdef; nw=1"]
        assert dict(_http_mock(client).cookies) == {}


# ---------------------------------------------------------------------------
# TestErrorResponses
# ---------------------------------------------------------------------------


class TestErrorResponses:
    """Unit tests for EhClient error-path behaviour (404, 503, timeout)."""

    async def test_get_previews_raises_value_error_on_404(self):
        """get_previews should raise ValueError when gallery page returns 404."""
        import pytest

        client = _build_eh_client()
        resp_404 = _make_http_response(404)
        _http_mock(client).get = AsyncMock(return_value=resp_404)

        with pytest.raises(ValueError, match="not found"):
            await client.get_previews(99999, "deadbeef12")

    async def test_get_image_tokens_raises_value_error_on_404(self):
        """get_image_tokens should raise ValueError for a 404 detail page."""
        import pytest

        client = _build_eh_client()
        resp_404 = _make_http_response(404)
        _http_mock(client).get = AsyncMock(return_value=resp_404)

        with pytest.raises(ValueError, match="not found"):
            await client.get_image_tokens(33333, "deadbeef56", 5)

    async def test_api_raises_value_error_on_error_field(self):
        """_api should raise ValueError when the JSON response contains 'error'."""
        import pytest

        client = _build_eh_client()
        resp = _make_http_response(200)
        resp.json = MagicMock(return_value={"error": "gallery not found"})
        _http_mock(client).post = AsyncMock(return_value=resp)

        with pytest.raises(ValueError, match="E-H API error"):
            await client._api({"method": "gdata", "gidlist": [[1, "tok"]], "namespace": 1})


# ---------------------------------------------------------------------------
# TestArchiveDownload
# ---------------------------------------------------------------------------


class TestArchiveDownload:
    """Unit tests for EhClient.download_image_with_retry and showpage API parsing."""

    async def test_download_image_with_retry_succeeds_on_first_attempt(self):
        """download_image_with_retry should return image data when first attempt succeeds."""

        client = _build_eh_client()

        # PNG magic bytes (8 bytes) + padding to exceed the 100-byte minimum
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200

        showpage_resp = {
            "i3": '<img id="img" src="https://cdn.example.com/001.png" style="max-width:100%">',
            "i6": "",
        }
        api_resp = _make_http_response(200)
        api_resp.json = MagicMock(return_value=showpage_resp)
        _http_mock(client).post = AsyncMock(return_value=api_resp)

        img_resp = _make_http_response(200, content=png_bytes)
        _image_http_mock(client).get = AsyncMock(return_value=img_resp)

        image_data, media_type, ext = await client.download_image_with_retry(
            showkey="testshowkey1", gid=12345, page=1, imgkey="abcdef1234"
        )

        assert image_data == png_bytes
        assert media_type == "image/png"
        assert ext == "png"

    async def test_download_image_bytes_sends_cookie_header(self):
        """Image downloads should keep ExHentai cookies after shared client refactor."""
        client = _build_eh_client({"ipb_member_id": "123456", "ipb_pass_hash": "abcdef"}, use_ex=True)
        jpg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 200
        _image_http_mock(client).get = AsyncMock(return_value=_make_http_response(200, content=jpg_bytes))

        image_data, media_type, ext = await client._download_image_bytes(
            "https://exhentai.org/fullimg/example.jpg",
            gid=12345,
            page=1,
            imgkey="abcdef1234",
        )

        assert image_data == jpg_bytes
        assert media_type == "image/jpeg"
        assert ext == "jpg"
        headers = _image_http_mock(client).get.call_args.kwargs["headers"]
        assert "ipb_member_id=123456" in headers["Cookie"]
        assert "ipb_pass_hash=abcdef" in headers["Cookie"]
        assert "nw=1" in headers["Cookie"]

    async def test_download_image_with_retry_raises_image509_error(self):
        """download_image_with_retry should raise Image509Error immediately for 509 URLs."""
        import pytest

        from services.eh_client import Image509Error

        client = _build_eh_client()

        showpage_resp = {
            "i3": '<img id="img" src="https://cdn.example.com/509.gif" style="max-width:100%">',
            "i6": "",
        }
        api_resp = _make_http_response(200)
        api_resp.json = MagicMock(return_value=showpage_resp)
        _http_mock(client).post = AsyncMock(return_value=api_resp)

        with pytest.raises(Image509Error, match="509"):
            await client.download_image_with_retry(showkey="testshowkey2", gid=12345, page=1, imgkey="abcdef1234")


# ---------------------------------------------------------------------------
# TestEhGalleryPreviews
# ---------------------------------------------------------------------------


class TestEhGalleryPreviews:
    """GET /api/eh/gallery/{gid}/{token}/previews"""

    async def test_gallery_previews_returns_thumbnails(self, client):
        """Should return preview thumbnail URLs indexed by page number."""
        eh_mock = _make_eh_client_mock()

        with (
            patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=eh_mock),
            patch("services.cache.get_preview_cache", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_preview_cache", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/gallery/12345/abcdef/previews")

        assert resp.status_code == 200
        data = resp.json()
        assert data["gid"] == 12345
        assert "previews" in data
        assert "1" in data["previews"]

    async def test_gallery_previews_sad_panda_returns_403(self, client):
        """Sad Panda PermissionError during preview fetch should return 403."""
        eh_mock = _make_eh_client_mock()
        eh_mock.get_previews = AsyncMock(side_effect=PermissionError("Sad Panda"))

        with (
            patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=eh_mock),
            patch("services.cache.get_preview_cache", new_callable=AsyncMock, return_value=None),
            patch("plugins.builtin.ehentai._browse_gallery.push_system_alert", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/gallery/12345/abcdef/previews")

        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# TestEhGalleryImages
# ---------------------------------------------------------------------------


class TestEhGalleryImages:
    """GET /api/eh/gallery/{gid}/{token}/images"""

    async def test_gallery_images_returns_token_map(self, client):
        """Should return image token map and preview URLs for a gallery."""
        eh_mock = _make_eh_client_mock()

        with (
            patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=eh_mock),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_imagelist_cache", new_callable=AsyncMock),
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=_FAKE_GALLERY_META),
            patch("services.cache.get_preview_cache", new_callable=AsyncMock, return_value={}),
            patch("services.cache.set_preview_cache", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/gallery/12345/abcdef/images")

        assert resp.status_code == 200
        data = resp.json()
        assert data["gid"] == 12345
        assert "images" in data
        assert "1" in data["images"]

    async def test_gallery_images_cache_hit_returns_without_client_call(self, client):
        """Cached image token list should be returned without calling EH client."""
        cached_tokens = {"1": "pt_abc", "2": "pt_def"}

        with (
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value=cached_tokens),
            patch("services.cache.get_preview_cache", new_callable=AsyncMock, return_value={}),
        ):
            resp = await client.get("/api/eh/gallery/12345/abcdef/images")

        assert resp.status_code == 200
        data = resp.json()
        assert data["gid"] == 12345
        assert data["images"] == cached_tokens


# ---------------------------------------------------------------------------
# TestEhGalleryImagesPaginated
# ---------------------------------------------------------------------------


class TestEhGalleryImagesPaginated:
    """GET /api/eh/gallery/{gid}/{token}/images-paginated"""

    async def test_gallery_images_paginated_cache_hit_returns_result(self, client):
        """When gallery and detail page are cached, returns window without EH HTTP calls."""
        gallery_cache = _FAKE_GALLERY_META.copy()  # pages=30
        cached_detail_page = {
            "tokens": {"1": "tok001", "2": "tok002"},
            "previews": {"1": "https://ehgt.org/p/001.jpg", "2": "https://ehgt.org/p/002.jpg"},
        }

        with (
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=gallery_cache),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=cached_detail_page),
            patch("services.cache.set_json", new_callable=AsyncMock),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value={}),
            patch("services.cache.set_imagelist_cache", new_callable=AsyncMock),
            patch("services.cache.get_preview_cache", new_callable=AsyncMock, return_value={}),
            patch("services.cache.set_preview_cache", new_callable=AsyncMock),
        ):
            resp = await client.get(
                "/api/eh/gallery/12345/abcdef/images-paginated",
                params={"start_page": 0, "count": 2},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["gid"] == 12345
        assert "images" in data
        assert "has_more" in data
        assert data["total"] == 30

    async def test_gallery_images_paginated_out_of_range_returns_empty(self, client):
        """start_page >= total_pages should return empty image list immediately."""
        gallery_cache = _FAKE_GALLERY_META.copy()  # pages=30

        with patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=gallery_cache):
            resp = await client.get(
                "/api/eh/gallery/12345/abcdef/images-paginated",
                params={"start_page": 100, "count": 20},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["images"] == []
        assert data["has_more"] is False
        assert data["total"] == 30

    async def test_gallery_images_paginated_uses_cookie_aware_http_helper(self, client):
        """Reader token fetches must use EhClient._http_get so EH cookies are sent."""
        gallery_cache = _FAKE_GALLERY_META.copy()
        eh_mock = _make_eh_client_mock()
        eh_mock.base_url = "https://exhentai.org"
        eh_mock._http = MagicMock()
        eh_mock._http.get = AsyncMock(side_effect=AssertionError("raw shared client must not be used"))
        eh_mock._http_get = AsyncMock(return_value=_make_http_response(200, text="<html>detail page</html>"))
        eh_mock._check_auth = MagicMock(return_value=None)
        eh_mock._parse_detail_html = MagicMock(
            return_value=(
                {1: "tok001", 2: "tok002"},
                {1: "https://ehgt.org/p/001.jpg", 2: "https://ehgt.org/p/002.jpg"},
            )
        )

        with (
            patch("plugins.builtin.ehentai._browse_paginated._make_client", return_value=eh_mock),
            patch("plugins.builtin.ehentai._browse_proxy_favorites._make_client", return_value=eh_mock),
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=gallery_cache),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_json", new_callable=AsyncMock),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value={}),
            patch("services.cache.set_imagelist_cache", new_callable=AsyncMock),
            patch("services.cache.get_preview_cache", new_callable=AsyncMock, return_value={}),
            patch("services.cache.set_preview_cache", new_callable=AsyncMock),
        ):
            resp = await client.get(
                "/api/eh/gallery/12345/abcdef/images-paginated",
                params={"start_page": 0, "count": 2},
            )

        assert resp.status_code == 200
        eh_mock._http.get.assert_not_awaited()
        eh_mock._http_get.assert_awaited_once_with("https://exhentai.org/g/12345/abcdef/?p=0")
        data = resp.json()
        assert data["images"] == [{"page": 1, "token": "tok001"}, {"page": 2, "token": "tok002"}]


# ---------------------------------------------------------------------------
# TestEhPreviewUrlExpiry
# ---------------------------------------------------------------------------


class TestEhPreviewUrlExpiry:
    """Preview URLs on *.hath.network are signed and expire.

    Measured 2026-12-22: cached URLs from 98 hours earlier all answered 404
    "Invalid or expired request", while freshly scraped ones loaded. They were
    kept for 7 days, so reopening a gallery showed broken previews.
    """

    MAX_AGE = 3600

    @pytest.fixture
    def store(self, mock_redis):
        """Dict-backed Redis that records the TTL of every write."""
        data: dict[str, tuple[int, Any]] = {}

        async def setex(key, ttl, value):
            data[key] = (ttl, value)

        async def get(key):
            return data[key][1] if key in data else None

        mock_redis.setex = AsyncMock(side_effect=setex)
        mock_redis.get = AsyncMock(side_effect=get)
        data["eh:gallery:12345"] = (86400, json.dumps({**_FAKE_GALLERY_META, "pages": 200}))
        return data

    @staticmethod
    def _client_mock(first_page: int):
        eh_mock = _make_eh_client_mock()
        eh_mock.base_url = "https://e-hentai.org"
        eh_mock._http_get = AsyncMock(return_value=_make_http_response(200, text="<html></html>"))
        eh_mock._check_auth = MagicMock(return_value=None)
        pages = range(first_page, first_page + 20)
        eh_mock._parse_detail_html = MagicMock(
            return_value=({p: f"tok{p}" for p in pages}, {p: f"https://n.hath.network/{p}.webp" for p in pages})
        )
        return eh_mock

    @staticmethod
    def _browser_max_age(resp) -> int:
        return int(resp.headers["cache-control"].split("max-age=")[1])

    async def test_previews_endpoint_does_not_keep_signed_urls_past_their_lifetime(self, client, store):
        with patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=self._client_mock(1)):
            resp = await client.get("/api/eh/gallery/12345/abcdef/previews")

        assert resp.status_code == 200
        assert store["eh:previews:12345"][0] <= self.MAX_AGE
        assert self._browser_max_age(resp) <= self.MAX_AGE

    async def test_reader_window_does_not_keep_signed_urls_past_their_lifetime(self, client, store):
        with patch("plugins.builtin.ehentai._browse_paginated._make_client", return_value=self._client_mock(1)):
            resp = await client.get("/api/eh/gallery/12345/abcdef/images-paginated")

        assert resp.status_code == 200
        assert store["eh:imgpage:12345:0"][0] <= self.MAX_AGE
        assert self._browser_max_age(resp) <= self.MAX_AGE
        # pTokens do not expire and keep their long-lived cache.
        assert store["eh:imagelist:12345"][0] > self.MAX_AGE

    async def test_all_images_endpoint_does_not_keep_signed_urls_past_their_lifetime(self, client, store):
        with patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=_make_eh_client_mock()):
            resp = await client.get("/api/eh/gallery/12345/abcdef/images")

        assert resp.status_code == 200
        assert self._browser_max_age(resp) <= self.MAX_AGE

    async def test_reader_window_does_not_renew_previews_cached_by_the_detail_page(self, client, store):
        """Merging into that cache restarted its TTL, so old URLs in it never expired."""
        before = (60, json.dumps({"1": "https://n.hath.network/old.webp"}))
        store["eh:previews:12345"] = before

        with patch("plugins.builtin.ehentai._browse_paginated._make_client", return_value=self._client_mock(101)):
            await client.get("/api/eh/gallery/12345/abcdef/images-paginated", params={"start_page": 100})

        assert store["eh:previews:12345"] == before

    async def test_detail_page_after_reader_opened_mid_gallery_still_gets_first_previews(self, client, store):
        with patch("plugins.builtin.ehentai._browse_paginated._make_client", return_value=self._client_mock(101)):
            await client.get("/api/eh/gallery/12345/abcdef/images-paginated", params={"start_page": 100})
        with patch("plugins.builtin.ehentai._browse_gallery._make_client", return_value=_make_eh_client_mock()):
            resp = await client.get("/api/eh/gallery/12345/abcdef/previews")

        assert "1" in resp.json()["previews"]


# ---------------------------------------------------------------------------
# TestEhImageProxy
# ---------------------------------------------------------------------------


class TestEhImageProxy:
    """GET /api/eh/image-proxy/{gid}/{page}"""

    async def test_image_proxy_serves_cached_image(self, client):
        """Should return cached image bytes without making any EH requests."""
        fake_jpeg = b"\xff\xd8\xff" + b"\x00" * 100

        with patch("services.cache.get_proxied_image", new_callable=AsyncMock, return_value=fake_jpeg):
            resp = await client.get("/api/eh/image-proxy/12345/1")

        assert resp.status_code == 200
        assert resp.content == fake_jpeg

    async def test_image_proxy_missing_imagelist_returns_404(self, client):
        """If image token map is not in cache, should return 404 instructing caller to fetch /images first."""
        with (
            patch("services.cache.get_proxied_image", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=None),
        ):
            resp = await client.get("/api/eh/image-proxy/12345/1")

        assert resp.status_code == 404
        assert "images" in resp.json()["detail"].lower()

    async def test_image_proxy_missing_ptoken_fetches_detail_page_on_demand(self, client):
        """pToken absent from imagelist but gallery cache present → proxy fetches the
        containing EH detail page itself (EhViewer getPTokenFromInternet pattern)
        instead of returning 404 during a distant page jump."""
        gallery_cache = _FAKE_GALLERY_META.copy()  # token="abcdef", pages=30
        fake_jpeg = b"\xff\xd8\xff" + b"\x00" * 10

        eh_mock = _make_eh_client_mock()
        eh_mock.base_url = "https://exhentai.org"
        eh_mock._http_get = AsyncMock(return_value=_make_http_response(200, text="<html>detail page</html>"))
        eh_mock._check_auth = MagicMock(return_value=None)
        eh_mock._parse_detail_html = MagicMock(return_value=({25: "tok025"}, {25: "https://ehgt.org/p/025.jpg"}))
        eh_mock.get_image_url = AsyncMock(return_value="https://example.org/fullimg/25.jpg")
        eh_mock.fetch_image_bytes = AsyncMock(return_value=(fake_jpeg, "image/jpeg"))

        with (
            patch("plugins.builtin.ehentai._browse_paginated._make_client", return_value=eh_mock),
            patch("plugins.builtin.ehentai._browse_proxy_favorites._make_client", return_value=eh_mock),
            patch("services.cache.get_proxied_image", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value={"1": "tok001"}),
            patch("services.cache.set_imagelist_cache", new_callable=AsyncMock) as set_imagelist,
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=gallery_cache),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.set_json", new_callable=AsyncMock) as set_json,
            patch("services.cache.set_proxied_image", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/image-proxy/12345/25")

        assert resp.status_code == 200
        assert resp.content == fake_jpeg
        # page 25 lives on detail page (25-1)//20 = 1
        eh_mock._http_get.assert_awaited_once_with("https://exhentai.org/g/12345/abcdef/?p=1")
        eh_mock.get_image_url.assert_awaited_once_with("tok025", 12345, 25)
        # fetched tokens must be written back to the per-detail-page cache…
        set_json.assert_awaited_once()
        assert set_json.await_args is not None
        assert set_json.await_args.args[0] == "eh:imgpage:12345:1"
        assert set_json.await_args.args[1]["tokens"] == {"25": "tok025"}
        # …and merged into imagelist:{gid} so later pages resolve without refetch
        set_imagelist.assert_awaited_once_with(12345, {"1": "tok001", "25": "tok025"})

    async def test_image_proxy_missing_ptoken_without_gallery_cache_returns_404(self, client):
        """No pToken and no gallery cache (so no gallery token to fetch with) → 404, no EH request."""
        with (
            patch("plugins.builtin.ehentai._browse_paginated._make_client") as make_client,
            patch("services.cache.get_proxied_image", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value={"1": "tok001"}),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=None),
        ):
            resp = await client.get("/api/eh/image-proxy/12345/25")

        assert resp.status_code == 404
        make_client.assert_not_called()

    async def test_image_proxy_imgpage_cache_hit_resolves_token_without_detail_fetch(self, client):
        """eh:imgpage:{gid}:{dp} cache hit → pToken resolved from it, no EH detail-page request."""
        fake_jpeg = b"\xff\xd8\xff" + b"\x00" * 10

        eh_mock = _make_eh_client_mock()
        eh_mock._http_get = AsyncMock(side_effect=AssertionError("detail page must not be fetched"))
        eh_mock.get_image_url = AsyncMock(return_value="https://example.org/fullimg/25.jpg")
        eh_mock.fetch_image_bytes = AsyncMock(return_value=(fake_jpeg, "image/jpeg"))

        with (
            patch("plugins.builtin.ehentai._browse_paginated._make_client", return_value=eh_mock),
            patch("plugins.builtin.ehentai._browse_proxy_favorites._make_client", return_value=eh_mock),
            patch("services.cache.get_proxied_image", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value={"1": "tok001"}),
            patch(
                "services.cache.get_json",
                new_callable=AsyncMock,
                return_value={"tokens": {"25": "tok025"}, "previews": {}},
            ) as get_json,
            patch("services.cache.set_proxied_image", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/image-proxy/12345/25")

        assert resp.status_code == 200
        assert resp.content == fake_jpeg
        get_json.assert_awaited_once_with("eh:imgpage:12345:1")
        eh_mock._http_get.assert_not_awaited()
        eh_mock.get_image_url.assert_awaited_once_with("tok025", 12345, 25)

    async def test_image_proxy_upstream_timeout_returns_504(self, client):
        """An EH client timeout should become a controlled gateway timeout response."""
        eh_mock = _make_eh_client_mock()
        eh_mock.get_image_url = AsyncMock(side_effect=httpx.ConnectTimeout("connect timed out"))

        with (
            patch("plugins.builtin.ehentai._browse_proxy_favorites._make_client", return_value=eh_mock),
            patch("services.cache.get_proxied_image", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value={"1": "tok001"}),
        ):
            resp = await client.get("/api/eh/image-proxy/12345/1")

        assert resp.status_code == 504
        assert resp.json()["detail"] == "EH image request timed out"

    async def test_image_proxy_cache_hit_does_not_consume_rate_budget(self, client, mock_redis):
        """A Redis cache hit serves bytes without any outbound EH fetch, so it must not
        spend the per-user EH quota.

        Mirrors the thumb-proxy fix in TestEhThumbProxy: the budget exists to bound
        outbound traffic to EH, so charging it against cache hits let ordinary fast
        page-flipping through already-fetched pages exhaust the whole budget.
        """
        fake_jpeg = b"\xff\xd8\xff" + b"\x00" * 10

        with (
            # LAN clients bypass the limiter outright; the bug only bites public ones.
            patch("plugins.builtin.ehentai._browse_proxy_favorites._is_private", return_value=False),
            patch(
                "plugins.builtin.ehentai._browse_proxy_favorites.check_rate_limit", new_callable=AsyncMock
            ) as rate_limit,
            patch("services.cache.get_proxied_image", new_callable=AsyncMock, return_value=fake_jpeg),
        ):
            resp = await client.get("/api/eh/image-proxy/12345/1")

        assert resp.status_code == 200
        assert resp.content == fake_jpeg
        rate_limit.assert_not_called()

    async def test_image_proxy_cache_miss_still_consumes_rate_budget(self, client, mock_redis):
        """A cache miss reaches beyond our own cache toward EH, so the per-user limit
        must still apply, keyed per-endpoint under `img_proxy:eh:` (not `eh_thumb:`,
        the sibling thumb-proxy endpoint's key)."""
        with (
            patch("plugins.builtin.ehentai._browse_proxy_favorites._is_private", return_value=False),
            patch(
                "plugins.builtin.ehentai._browse_proxy_favorites.check_rate_limit", new_callable=AsyncMock
            ) as rate_limit,
            patch("services.cache.get_proxied_image", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_imagelist_cache", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("services.cache.get_gallery_cache", new_callable=AsyncMock, return_value=None),
        ):
            resp = await client.get("/api/eh/image-proxy/12345/1")

        # No imagelist cache and no gallery cache to fall back on → 404, but the
        # rate check happens before that resolution step, so it is still charged.
        assert resp.status_code == 404
        rate_limit.assert_awaited_once()
        key = rate_limit.await_args.args[0]
        assert key.startswith("img_proxy:eh:")


# ---------------------------------------------------------------------------
# TestEhErrorParsing
# ---------------------------------------------------------------------------


class TestEhErrorParsing:
    """Test EH-specific PermissionError → HTTP status code mapping."""

    async def test_toplist_509_bandwidth_error_returns_403(self, client):
        """PermissionError with '509' on toplist endpoint should return 403 (bandwidth exceeded)."""
        eh_mock = _make_eh_client_mock()
        eh_mock.get_toplist = AsyncMock(side_effect=PermissionError("bandwidth 509 exceeded"))

        with (
            patch("plugins.builtin.ehentai._browse_listing._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("plugins.builtin.ehentai._browse_listing.push_system_alert", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/toplists", params={"tl": 11})

        assert resp.status_code == 403

    async def test_toplist_sad_panda_returns_403(self, client):
        """PermissionError with 'Sad Panda' on toplist endpoint should return 403 (access denied)."""
        eh_mock = _make_eh_client_mock()
        eh_mock.get_toplist = AsyncMock(side_effect=PermissionError("Sad Panda"))

        with (
            patch("plugins.builtin.ehentai._browse_listing._make_client", return_value=eh_mock),
            patch("services.cache.get_json", new_callable=AsyncMock, return_value=None),
            patch("plugins.builtin.ehentai._browse_listing.push_system_alert", new_callable=AsyncMock),
        ):
            resp = await client.get("/api/eh/toplists", params={"tl": 11})

        assert resp.status_code == 403
