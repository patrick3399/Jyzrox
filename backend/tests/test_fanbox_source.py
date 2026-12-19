"""Regression coverage for native Fanbox policy selection and downloads."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from plugins.builtin.fanbox.policy import FanboxDownloadPolicy, fanbox_policy_from_options
from plugins.builtin.fanbox.source import FanboxSourcePlugin, _media_urls


@pytest.fixture(autouse=True)
def _linked_fanbox_session(monkeypatch):
    """Resolve a fixed cookie jar so these tests reach the patched httpx client."""

    async def _resolve(credentials):
        return {"FANBOXSESSID": "test"}, None, False

    monkeypatch.setattr("services.fanbox_session.resolve_cookies_and_session", _resolve)


def test_policy_keeps_credential_scope_separate_from_selection():
    assert FanboxDownloadPolicy(content="free_only").includes_fee(0)
    assert not FanboxDownloadPolicy(content="free_only").includes_fee(500)
    assert FanboxDownloadPolicy(content="paid_only").includes_fee(500)
    assert not FanboxDownloadPolicy(content="paid_only").includes_fee(0)
    assert FanboxDownloadPolicy(content="price_range", fee_min=300, fee_max=500).includes_fee(500)
    assert not FanboxDownloadPolicy(content="price_range", fee_min=300, fee_max=500).includes_fee(600)


def test_price_range_requires_a_bound():
    with pytest.raises(ValueError, match="price_range"):
        fanbox_policy_from_options({"fanbox": {"content": "price_range"}})


def test_credential_flows_offer_only_browser_login():
    plugin = FanboxSourcePlugin()
    flows = plugin.credential_flows()
    assert len(flows) == 1
    assert flows[0].flow_type == "oauth"
    assert flows[0].oauth_config.auth_url_endpoint == "/api/settings/credentials/fanbox/login-url"
    assert flows[0].oauth_config.callback_endpoint == "/api/settings/credentials/fanbox/login-callback"
    assert plugin.meta.credential_schema == []


async def test_verify_credential_accepts_only_a_linked_session():
    from cryptography.hazmat.primitives.asymmetric import ec

    from services import fanbox_session as fs

    plugin = FanboxSourcePlugin()
    blob = {"sessid": "s", "key_pem": fs._dump_key(ec.generate_private_key(ec.SECP256R1()))}
    assert (await plugin.verify_credential(blob)).valid
    assert (await plugin.verify_credential(json.dumps(blob))).valid
    # Legacy manual cookie shapes and empty credentials are not a linked session.
    assert not (await plugin.verify_credential({"fanboxsessid": "abc"})).valid
    assert not (await plugin.verify_credential("abc")).valid
    assert not (await plugin.verify_credential({})).valid


def test_media_selection_honors_media_policy():
    post = {
        "coverImageUrl": "https://cdn.test/cover.jpg",
        "body": {
            "images": [{"originalUrl": "https://cdn.test/image.png"}],
            "files": [
                {"url": "https://cdn.test/movie.mp4"},
                {"url": "https://cdn.test/source.zip"},
            ],
        },
    }
    assert _media_urls(post, FanboxDownloadPolicy()) == [
        "https://cdn.test/cover.jpg",
        "https://cdn.test/image.png",
        "https://cdn.test/movie.mp4",
    ]
    assert _media_urls(post, FanboxDownloadPolicy(include_videos=False, include_files=True)) == [
        "https://cdn.test/cover.jpg",
        "https://cdn.test/image.png",
        "https://cdn.test/source.zip",
    ]


class _Response:
    def __init__(self, status_code=200, payload=None, content=b"image", headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.content = content
        self.headers = headers or {"content-type": "image/jpeg"}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://api.fanbox.cc/post.info")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("bad status", request=request, response=response)


class _Client:
    def __init__(self, *args, **kwargs):
        self.posts = kwargs.pop("posts") if "posts" in kwargs else None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url, **kwargs):
        if "post.info" in url:
            return _Response(
                payload={
                    "body": {
                        "id": "42",
                        "title": "Paid post",
                        "feeRequired": 500,
                        "creatorId": "artist",
                        "publishedDatetime": "2026-07-11T00:00:00+00:00",
                        "body": {"images": [{"originalUrl": "https://cdn.test/42.jpg"}]},
                    }
                }
            )
        return _Response()


class _DiscoveryClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url, **kwargs):
        if "paginateCreator" in url:
            return _Response(payload={"body": ["https://api.fanbox.cc/page/1"]})
        return _Response(
            payload={
                "body": [
                    {"id": "paid", "title": "Paid", "feeRequired": 500, "publishedDatetime": "2026-07-11T00:00:00Z"},
                    {"id": "free", "title": "Free", "feeRequired": 0, "publishedDatetime": "2026-07-10T00:00:00Z"},
                ]
            }
        )


@pytest.mark.asyncio
async def test_paid_post_is_filtered_before_media_request(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _Client)
    plugin = FanboxSourcePlugin()
    callback = AsyncMock()
    options = {"fanbox": {"content": "free_only"}, "diagnostic_ctx": {}}

    result = await plugin.download(
        "https://www.fanbox.cc/@artist/posts/42",
        tmp_path,
        on_file=callback,
        options=options,
    )

    assert result.status == "done"
    assert result.downloaded == 0
    assert options["diagnostic_ctx"]["source_summary"]["skipped_policy"] == 1
    callback.assert_not_awaited()


@pytest.mark.asyncio
async def test_accessible_post_writes_import_metadata(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _Client)
    plugin = FanboxSourcePlugin()
    callback = AsyncMock()

    result = await plugin.download(
        "https://artist.fanbox.cc/posts/42",
        tmp_path,
        on_file=callback,
        options={"fanbox": {"content": "accessible"}},
    )

    assert result.downloaded == 1
    media = tmp_path / "42_p0001.jpg"
    assert media.read_bytes() == b"image"
    assert json.loads((tmp_path / "42_p0001.jpg.json").read_text())["fee_required"] == 500
    callback.assert_awaited_once_with(media, None)


@pytest.mark.asyncio
async def test_creator_discovery_applies_policy_but_advances_all_post_boundary(monkeypatch):
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _DiscoveryClient)
    monkeypatch.setattr("plugins.builtin.fanbox.source.get_typed_download_delay", AsyncMock(return_value=0))
    works, latest_id = await FanboxSourcePlugin().discover_posts(
        "https://www.fanbox.cc/@artist",
        None,
        FanboxDownloadPolicy(content="free_only"),
        None,
    )

    assert [work.source_id for work in works] == ["free"]
    assert latest_id == "paid"


# --- Fanbox API wrapped-body shapes (seen live 2026-11-07) ---------------------
# paginateCreator now returns {"pageUrls": [...]}, listCreator {"posts": [...]}
# and post.info {"post": {...}}.  The bare-list parser silently found nothing,
# so subscriptions were recorded as up_to_date with no boundary.


class _WrappedDiscoveryClient(_DiscoveryClient):
    async def get(self, url, **kwargs):
        if "paginateCreator" in url:
            return _Response(payload={"body": {"pageUrls": ["https://api.fanbox.cc/post.listCreator?page=1"]}})
        return _Response(
            payload={
                "body": {
                    "posts": [
                        {
                            "id": "paid",
                            "title": "Paid",
                            "feeRequired": 500,
                            "publishedDatetime": "2026-11-03T12:08:00+09:00",
                            "cover": {"type": "cover_image", "url": "https://cdn.test/paid-cover.jpeg"},
                        },
                        {
                            "id": "free",
                            "title": "Free",
                            "feeRequired": 0,
                            "publishedDatetime": "2026-11-01T16:05:06+09:00",
                        },
                    ]
                }
            }
        )


class _UnknownShapeDiscoveryClient(_DiscoveryClient):
    async def get(self, url, **kwargs):
        return _Response(payload={"body": {"somethingElse": []}})


@pytest.mark.asyncio
async def test_creator_discovery_reads_wrapped_page_urls_and_posts(monkeypatch):
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _WrappedDiscoveryClient)
    monkeypatch.setattr("plugins.builtin.fanbox.source.get_typed_download_delay", AsyncMock(return_value=0))
    works, latest_id = await FanboxSourcePlugin().discover_posts(
        "https://www.fanbox.cc/@artist",
        None,
        FanboxDownloadPolicy(content="paid_only"),
        "session",
    )

    assert [work.source_id for work in works] == ["paid"]
    assert works[0].thumbnail_url == "https://cdn.test/paid-cover.jpeg"
    assert latest_id == "paid"


@pytest.mark.asyncio
async def test_creator_discovery_unknown_body_shape_raises_instead_of_reporting_up_to_date(monkeypatch):
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _UnknownShapeDiscoveryClient)
    monkeypatch.setattr("plugins.builtin.fanbox.source.get_typed_download_delay", AsyncMock(return_value=0))

    with pytest.raises(ValueError, match="pageUrls"):
        await FanboxSourcePlugin().discover_posts(
            "https://www.fanbox.cc/@artist", None, FanboxDownloadPolicy(), "session"
        )


def _post_info_client(post: dict):
    class _PostInfoClient(_Client):
        async def get(self, url, **kwargs):
            if "post.info" in url:
                return _Response(payload={"body": {"post": post}})
            return _Response()

    return _PostInfoClient


@pytest.mark.asyncio
async def test_download_reads_post_from_wrapped_post_info_body(monkeypatch, tmp_path: Path):
    post = {
        "id": "42",
        "title": "Paid post",
        "feeRequired": 500,
        "isRestricted": False,
        "creatorId": "artist",
        "publishedDatetime": "2026-11-03T12:08:00+09:00",
        "coverImageUrl": None,
        "body": {"text": "", "images": [{"originalUrl": "https://cdn.test/42.png"}]},
    }
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _post_info_client(post))
    monkeypatch.setattr("plugins.builtin.fanbox.source.get_typed_download_delay", AsyncMock(return_value=0))

    result = await FanboxSourcePlugin().download(
        "https://www.fanbox.cc/@artist/posts/42",
        tmp_path,
        options={"fanbox": {"content": "paid_only"}},
    )

    assert (result.status, result.downloaded, result.total) == ("done", 1, 1)
    assert json.loads((tmp_path / "42_p0001.png.json").read_text())["fee_required"] == 500


@pytest.mark.asyncio
async def test_restricted_post_with_null_body_is_skipped_not_saved_as_cover_only(monkeypatch, tmp_path: Path):
    post = {
        "id": "42",
        "title": "Locked",
        "feeRequired": 500,
        "isRestricted": True,
        "creatorId": "artist",
        "coverImageUrl": "https://cdn.test/cover.jpeg",
        "body": None,
    }
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _post_info_client(post))
    callback = AsyncMock()
    options = {"fanbox": {"content": "accessible"}, "diagnostic_ctx": {}}

    result = await FanboxSourcePlugin().download(
        "https://www.fanbox.cc/@artist/posts/42", tmp_path, on_file=callback, options=options
    )

    assert (result.status, result.downloaded, result.total) == ("done", 0, 0)
    assert options["diagnostic_ctx"]["source_summary"]["skipped_inaccessible"] == 1
    assert not list(tmp_path.iterdir())
    callback.assert_not_awaited()


def _status_client(status_code, *, content_type="application/json", retry_after=None, on="post.info"):
    class _C(_Client):
        async def get(self, url, **kwargs):
            if on in url:
                headers = {"content-type": content_type}
                if retry_after:
                    headers["retry-after"] = str(retry_after)
                return _Response(status_code=status_code, payload={}, headers=headers)
            return _Response(
                payload={
                    "body": {
                        "post": {
                            "id": "42",
                            "feeRequired": 0,
                            "isRestricted": False,
                            "body": {"images": [{"originalUrl": "https://cdn.test/1.png"}]},
                        }
                    }
                }
            )

    return _C


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [429, 503])
async def test_fanbox_post_info_throttled_returns_rate_limited_halt(monkeypatch, tmp_path, code):
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _status_client(code, retry_after=120))
    r = await FanboxSourcePlugin().download("https://www.fanbox.cc/@a/posts/42", tmp_path, options={})
    assert (r.status, r.halt, r.retry_after) == ("failed", "rate_limited", 120)


@pytest.mark.asyncio
async def test_fanbox_403_html_challenge_is_rate_limited_but_403_json_stays_inaccessible(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "plugins.builtin.fanbox.source.httpx.AsyncClient", _status_client(403, content_type="text/html")
    )
    r = await FanboxSourcePlugin().download("https://www.fanbox.cc/@a/posts/42", tmp_path, options={})
    assert r.halt == "rate_limited"
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _status_client(403))
    r = await FanboxSourcePlugin().download("https://www.fanbox.cc/@a/posts/42", tmp_path, options={})
    assert (r.status, r.halt) == ("done", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["pop_signature_required", "pop_key_registration_required"])
async def test_fanbox_403_pop_verification_returns_auth_halt_not_skipped_inaccessible(monkeypatch, tmp_path, error):
    # Fanbox answers a session that still needs browser proof-of-possession with
    # a JSON 403 on every post, free ones included. Reading it as "no access"
    # finished each job done with zero files and the subscription moved past them.
    class _C(_Client):
        async def get(self, url, **kwargs):
            return _Response(
                status_code=403,
                payload={"error": error, "body": {"redirectTo": "https://www.fanbox.cc/pop?mode=verify"}},
                headers={"content-type": "application/json; charset=utf-8"},
            )

    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _C)
    options = {"diagnostic_ctx": {}}
    r = await FanboxSourcePlugin().download("https://www.fanbox.cc/@a/posts/42", tmp_path, options=options)
    assert (r.status, r.halt) == ("failed", "auth")
    assert error in (r.error or "")
    assert options["diagnostic_ctx"]["source_summary"]["skipped_inaccessible"] == 0


@pytest.mark.asyncio
async def test_fanbox_401_returns_auth_halt_instead_of_done_with_zero_files(monkeypatch, tmp_path):
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _status_client(401))
    r = await FanboxSourcePlugin().download("https://www.fanbox.cc/@a/posts/42", tmp_path, options={})
    assert (r.status, r.halt) == ("failed", "auth")


@pytest.mark.asyncio
async def test_fanbox_media_429_stops_the_post_and_returns_rate_limited_halt(monkeypatch, tmp_path):
    monkeypatch.setattr("plugins.builtin.fanbox.source.httpx.AsyncClient", _status_client(429, on="cdn.test"))
    monkeypatch.setattr("plugins.builtin.fanbox.source.get_typed_download_delay", AsyncMock(return_value=0))
    r = await FanboxSourcePlugin().download("https://www.fanbox.cc/@a/posts/42", tmp_path, options={})
    assert (r.status, r.halt) == ("failed", "rate_limited")


def test_fanbox_display_name_is_plain_fanbox_in_plugin_meta_site_info_and_gdl_catalog():
    """Every catalog entry for source_id "fanbox" shows "Fanbox", not "Pixiv Fanbox"."""
    from plugins.builtin.gallery_dl import _sites

    meta = FanboxSourcePlugin.meta
    native = [s for s in meta.supported_sites if s.source_id == "fanbox"]
    gdl = [s for s in _sites.all_sites() if s.source_id == "fanbox"]

    assert meta.name == "Fanbox"
    assert native and {s.name for s in native} == {"Fanbox"}
    assert gdl and {s.name for s in gdl} == {"Fanbox"}
