"""Fanbox browser-assisted login endpoints (/api/settings/credentials/fanbox/*)."""

from unittest.mock import AsyncMock, patch

import httpx

from services.fanbox_session import FanboxLogin, FanboxLoginError

_ROUTER = "routers.settings_credentials_fanbox"
_URL = "/api/settings/credentials/fanbox/login-url"
_CALLBACK = "/api/settings/credentials/fanbox/login-callback"
_CALLBACK_URL = "https://www.fanbox.cc/auth/callback?code=c&state=s"


async def test_login_url_returns_authorize_url_and_pending_from_begin_login(client):
    with patch(f"{_ROUTER}.begin_login", new_callable=AsyncMock, return_value=("https://oauth/x", "pend")):
        resp = await client.get(_URL)
    assert resp.status_code == 200
    assert resp.json() == {"url": "https://oauth/x", "pending": "pend"}


async def test_login_url_fanbox_login_error_maps_to_502_with_message(client):
    with patch(f"{_ROUTER}.begin_login", new_callable=AsyncMock, side_effect=FanboxLoginError("no start")):
        resp = await client.get(_URL)
    assert resp.status_code == 502
    assert resp.json()["detail"] == "no start"


async def test_login_url_network_error_maps_to_502_unreachable(client):
    with patch(f"{_ROUTER}.begin_login", new_callable=AsyncMock, side_effect=httpx.ConnectError("boom")):
        resp = await client.get(_URL)
    assert resp.status_code == 502
    assert resp.json()["detail"] == "Fanbox is unreachable"


async def test_login_callback_success_returns_username_and_passes_account(client):
    mock = AsyncMock(return_value=FanboxLogin(user_id="7569288", name="Alice"))
    with patch(f"{_ROUTER}.complete_login", mock):
        resp = await client.post(_CALLBACK, json={"callback_url": _CALLBACK_URL, "pending": "pend", "account": "alt"})
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "username": "Alice"}
    mock.assert_awaited_once_with(_CALLBACK_URL, "pend", account="alt")


async def test_login_callback_fanbox_login_error_returns_400_with_its_message(client):
    err = FanboxLoginError("The callback URL is missing its code or state")
    with patch(f"{_ROUTER}.complete_login", new_callable=AsyncMock, side_effect=err):
        resp = await client.post(_CALLBACK, json={"callback_url": _CALLBACK_URL, "pending": "pend"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "The callback URL is missing its code or state"


async def test_login_callback_network_error_maps_to_502_unreachable(client):
    with patch(f"{_ROUTER}.complete_login", new_callable=AsyncMock, side_effect=httpx.ConnectError("boom")):
        resp = await client.post(_CALLBACK, json={"callback_url": _CALLBACK_URL, "pending": "pend"})
    assert resp.status_code == 502


async def test_fanbox_login_endpoints_reject_non_admin_member(make_client):
    begin = AsyncMock(return_value=("u", "p"))
    complete = AsyncMock()
    async with make_client(user_id=2, role="member") as ac:
        with patch(f"{_ROUTER}.begin_login", begin), patch(f"{_ROUTER}.complete_login", complete):
            r1 = await ac.get(_URL)
            r2 = await ac.post(_CALLBACK, json={"callback_url": _CALLBACK_URL, "pending": "p"})
    assert r1.status_code == 403
    assert r2.status_code == 403
    begin.assert_not_awaited()
    complete.assert_not_awaited()


async def test_fanbox_login_endpoints_require_auth_when_unauthenticated(unauthed_client):
    assert (await unauthed_client.get(_URL)).status_code == 401
    resp = await unauthed_client.post(_CALLBACK, json={"callback_url": _CALLBACK_URL, "pending": "p"})
    assert resp.status_code == 401
