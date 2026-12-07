"""Unit coverage for the Fanbox browser-assisted login: signing, PoP re-verify, login flow."""

import base64
import html
import json

import httpx
import pytest

from services import fanbox_session as fs


def test_sign_challenge_is_raw_rs_base64url_unpadded():
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    sig = fs._sign_challenge(key, "a-challenge-value")
    assert "=" not in sig and "+" not in sig and "/" not in sig
    assert len(base64.urlsafe_b64decode(sig + "===")) == 64


def test_jwk_has_p256_shape_and_32_byte_coords():
    from cryptography.hazmat.primitives.asymmetric import ec

    jwk = fs._jwk(ec.generate_private_key(ec.SECP256R1()))
    assert jwk["kty"] == "EC" and jwk["crv"] == "P-256" and jwk["key_ops"] == ["verify"]
    assert len(base64.urlsafe_b64decode(jwk["x"] + "===")) == 32
    assert len(base64.urlsafe_b64decode(jwk["y"] + "===")) == 32


def test_round_trip_key_pem_preserves_public_numbers():
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    back = fs._load_key(fs._dump_key(key))
    assert back.public_key().public_numbers() == key.public_key().public_numbers()


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _ReverifyClient:
    """Answers post.info with 403 pop_signature_required once, then 200; records
    that a pop.verifySignature POST happened in between."""

    def __init__(self):
        self.get_calls = 0
        self.verified = False

    async def get(self, url, params=None, headers=None):
        self.get_calls += 1
        if self.get_calls == 1:
            return _FakeResponse(403, {"error": "pop_signature_required", "body": {"redirectTo": "x"}})
        return _FakeResponse(200, {"body": {"post": {"id": "1"}}})

    async def post(self, url, headers=None, content=None):
        if url.endswith("pop.createChallenge"):
            return _FakeResponse(200, {"body": {"challenge": "chal"}})
        if url.endswith("pop.verifySignature"):
            self.verified = True
            return _FakeResponse(200, {"body": {}})
        raise AssertionError(f"unexpected POST {url}")


@pytest.mark.asyncio
async def test_api_get_reverifies_on_pop_signature_required_then_succeeds():
    from cryptography.hazmat.primitives.asymmetric import ec

    session = fs.FanboxSession(
        cookies={"FANBOXSESSID": "s"}, csrf_token="csrf", key=ec.generate_private_key(ec.SECP256R1())
    )
    client = _ReverifyClient()
    r = await fs.api_get(client, session, "https://api.fanbox.cc/post.info", params={"postId": "1"})
    assert client.verified is True
    assert client.get_calls == 2
    assert r.status_code == 200


class _PlainClient:
    def __init__(self):
        self.get_calls = 0

    async def get(self, url, params=None, headers=None):
        self.get_calls += 1
        return _FakeResponse(403, {"error": "pop_signature_required", "body": {}})


@pytest.mark.asyncio
async def test_api_get_without_session_does_not_reverify():
    # A session without a key cannot re-sign; the 403 must pass through untouched
    # so the plugin maps it to an auth halt.
    client = _PlainClient()
    r = await fs.api_get(client, None, "https://api.fanbox.cc/post.info", params={"postId": "1"})
    assert client.get_calls == 1
    assert r.status_code == 403


def _key():
    from cryptography.hazmat.primitives.asymmetric import ec

    return ec.generate_private_key(ec.SECP256R1())


def _blob(**extra):
    return {"sessid": "authed", "key_pem": fs._dump_key(_key()), **extra}


def test_session_from_credential_parses_stored_blob():
    blob = _blob(minted_at="2026-12-01")
    for value in (blob, json.dumps(blob)):
        session = fs.session_from_credential(value)
        assert session is not None
        assert session.cookies == {"FANBOXSESSID": "authed"}
        assert session.key is not None


def test_session_from_credential_rejects_legacy_fanboxsessid():
    assert fs.session_from_credential("abc") is None
    assert fs.session_from_credential({"fanboxsessid": "abc"}) is None
    assert fs.session_from_credential(None) is None
    assert fs.session_from_credential({"sessid": "abc"}) is None  # no key_pem
    assert fs.session_from_credential({"sessid": "abc", "key_pem": "not a pem"}) is None


async def test_resolve_requires_auth_for_legacy_manual_cookie():
    assert await fs.resolve_cookies_and_session({"fanboxsessid": "abc"}) == (None, None, True)
    assert await fs.resolve_cookies_and_session("abc") == (None, None, True)
    assert await fs.resolve_cookies_and_session(None) == (None, None, True)


async def test_resolve_linked_blob_returns_cookie_and_session():
    cookies, session, auth_required = await fs.resolve_cookies_and_session(_blob())
    assert cookies == {"FANBOXSESSID": "authed"} and session is not None and auth_required is False


@pytest.mark.parametrize(
    "url",
    [
        "http://www.fanbox.cc/auth/callback?code=c&state=s",  # scheme
        "https://evil.example/auth/callback?code=c&state=s",  # host
        "https://www.fanbox.cc.evil.example/auth/callback?code=c&state=s",  # suffix host
        "https://www.fanbox.cc/other?code=c&state=s",  # path
        "https://www.fanbox.cc/auth/callback?state=s",  # missing code
        "https://www.fanbox.cc/auth/callback?code=c",  # missing state
    ],
)
def test_parse_callback_rejects_non_fanbox_host_scheme_or_path(url):
    with pytest.raises(fs.FanboxLoginError):
        fs._parse_callback(url)


def test_parse_callback_accepts_fanbox_callback_and_returns_code_and_state():
    assert fs._parse_callback(" https://www.fanbox.cc/auth/callback?code=c1&state=s1 ") == ("c1", "s1")


def test_decode_pending_rejects_cookie_outside_fanbox_domain():
    good = {"name": "FANBOXSESSID", "value": "g", "domain": ".fanbox.cc", "path": "/"}
    assert fs._decode_pending(fs._encode_pending("s", [good])) == ("s", [good])
    bad = {**good, "domain": "evil.example"}
    with pytest.raises(fs.FanboxLoginError):
        fs._decode_pending(fs._encode_pending("s", [bad]))
    with pytest.raises(fs.FanboxLoginError):
        fs._decode_pending("%%not-base64%%")


class _Resp:
    def __init__(self, status=200, headers=None, text="", payload=None):
        self.status_code = status
        self.headers = headers or {}
        self.text = text
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


def _meta_page(csrf="csrf-1", user=None):
    md = {"csrfToken": csrf, "context": {"user": user or {}}}
    return f"<html><meta name=\"metadata\" content='{html.escape(json.dumps(md))}'></html>"


class _FakeBrowser:
    """Async-context-manager stand-in for browser_client with a real cookie jar."""

    def __init__(self, handler):
        self.cookies = httpx.Cookies()
        self.handler = handler
        self.calls: list[tuple[str, str, bytes | None]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None, headers=None):
        self.calls.append(("GET", url, None))
        return self.handler(self, "GET", url, None)

    async def post(self, url, headers=None, content=None):
        self.calls.append(("POST", url, content))
        return self.handler(self, "POST", url, content)


def _install(monkeypatch, handler):
    fake = _FakeBrowser(handler)
    stored: list[tuple] = []

    async def _set(source, value, credential_type, account=None):
        stored.append((source, value, credential_type, account))

    monkeypatch.setattr(fs, "browser_client", lambda **kw: fake)
    monkeypatch.setattr(fs, "set_credential", _set)
    return fake, stored


_AUTHORIZE = "https://oauth.secure.pixiv.net/v2/auth?state=st-1&code_challenge=x"
_CB = "https://www.fanbox.cc/auth/callback?code=c1&state=st-1"


def _pending(state="st-1"):
    guest = {"name": "FANBOXSESSID", "value": "guest", "domain": "www.fanbox.cc", "path": "/"}
    return fs._encode_pending(state, [guest])


async def test_complete_login_rejects_state_from_another_login_url_before_any_request(monkeypatch):
    def _boom(*a):
        raise AssertionError("no request may be made")

    fake, stored = _install(monkeypatch, _boom)
    with pytest.raises(fs.FanboxLoginError):
        await fs.complete_login(_CB, _pending(state="other-state"))
    assert fake.calls == [] and stored == []


async def test_begin_login_returns_authorize_url_and_pending_with_guest_session(monkeypatch):
    def _handler(client, method, url, content):
        assert url == "https://www.fanbox.cc/auth/start"
        client.cookies.set("FANBOXSESSID", "guest", domain="www.fanbox.cc", path="/")
        return _Resp(302, {"location": _AUTHORIZE})

    _install(monkeypatch, _handler)
    url, pending = await fs.begin_login()
    assert url == _AUTHORIZE
    state, cookies = fs._decode_pending(pending)
    assert state == "st-1"
    assert [(c["name"], c["value"]) for c in cookies] == [("FANBOXSESSID", "guest")]


async def test_begin_login_rejects_redirect_not_to_pixiv_oauth(monkeypatch):
    def _handler(client, method, url, content):
        client.cookies.set("FANBOXSESSID", "guest", domain="www.fanbox.cc", path="/")
        return _Resp(302, {"location": "https://evil.example/?state=st-1"})

    _install(monkeypatch, _handler)
    with pytest.raises(fs.FanboxLoginError):
        await fs.begin_login()


async def test_complete_login_replays_callback_with_guest_session_then_registers_key(monkeypatch):
    seen_guest = []

    def _handler(client, method, url, content):
        if url.startswith("https://www.fanbox.cc/auth/callback"):
            seen_guest.append(client.cookies.get("FANBOXSESSID"))
            assert "code=c1" in url and "state=st-1" in url
            return _Resp(302, {"location": "/pop?mode=register"})
        if url == "https://www.fanbox.cc/pop?mode=register":
            client.cookies.set("FANBOXSESSID", "authed", domain="www.fanbox.cc", path="/")
            return _Resp(200)
        if url == "https://www.fanbox.cc/":
            return _Resp(200, text=_meta_page(user={"userId": "7569288", "name": "Alice"}))
        if url.endswith("pop.createChallenge"):
            return _Resp(200, payload={"body": {"challenge": "chal"}})
        if url.endswith("pop.registerKey"):
            return _Resp(200, payload={"body": {}})
        raise AssertionError(f"unexpected {method} {url}")

    fake, stored = _install(monkeypatch, _handler)
    login = await fs.complete_login(_CB, _pending(), account="acct")

    assert seen_guest == ["guest"]
    assert login == fs.FanboxLogin(user_id="7569288", name="Alice")
    assert len(stored) == 1
    source, value, ctype, account = stored[0]
    assert (source, ctype, account) == ("fanbox", "minted_session", "acct")
    blob = json.loads(value)
    assert blob["sessid"] == "authed"
    register = next(c for c in fake.calls if c[1].endswith("pop.registerKey"))
    registered_jwk = json.loads(register[2])["publicKey"]
    assert fs._jwk(fs._load_key(blob["key_pem"])) == registered_jwk


async def test_complete_login_unauthenticated_callback_stores_nothing(monkeypatch):
    def _handler(client, method, url, content):
        if url.startswith("https://www.fanbox.cc/auth/callback"):
            return _Resp(400)
        if url == "https://www.fanbox.cc/":
            return _Resp(200, text=_meta_page(user={}))
        raise AssertionError(f"unexpected {method} {url}")

    fake, stored = _install(monkeypatch, _handler)
    with pytest.raises(fs.FanboxLoginError):
        await fs.complete_login(_CB, _pending())
    assert not any(c[0] == "POST" for c in fake.calls)
    assert stored == []


async def test_complete_login_does_not_follow_redirect_off_fanbox(monkeypatch):
    def _handler(client, method, url, content):
        if url.startswith("https://www.fanbox.cc/auth/callback"):
            return _Resp(302, {"location": "https://evil.example/steal"})
        if url == "https://www.fanbox.cc/":
            return _Resp(200, text=_meta_page(user={}))
        raise AssertionError(f"unexpected {method} {url}")

    fake, stored = _install(monkeypatch, _handler)
    with pytest.raises(fs.FanboxLoginError):
        await fs.complete_login(_CB, _pending())
    assert not any("evil.example" in c[1] for c in fake.calls)
    assert stored == []
