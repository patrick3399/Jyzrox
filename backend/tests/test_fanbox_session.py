"""Unit coverage for the minted Fanbox session: signing shape and PoP re-verify."""

import base64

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
    # The manual-FANBOXSESSID path has no key; the 403 must pass through untouched
    # so the plugin maps it to an auth halt.
    client = _PlainClient()
    r = await fs.api_get(client, None, "https://api.fanbox.cc/post.info", params={"postId": "1"})
    assert client.get_calls == 1
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_resolve_prefers_manual_cookie_over_minting(monkeypatch):
    async def _boom():
        raise AssertionError("must not mint when a manual cookie is present")

    monkeypatch.setattr(fs, "load_or_mint_session", _boom)
    cookies, session, auth_required = await fs.resolve_cookies_and_session({"fanboxsessid": "abc"})
    assert cookies == {"FANBOXSESSID": "abc"} and session is None and auth_required is False


@pytest.mark.asyncio
async def test_resolve_requires_auth_when_no_cookie_and_no_mint(monkeypatch):
    async def _none():
        return None

    monkeypatch.setattr(fs, "load_or_mint_session", _none)
    cookies, session, auth_required = await fs.resolve_cookies_and_session(None)
    assert cookies is None and session is None and auth_required is True


@pytest.mark.asyncio
async def test_load_or_mint_returns_none_without_phpsessid(monkeypatch):
    async def _no_cred(_source):
        return None

    monkeypatch.setattr(fs, "get_credential", _no_cred)
    assert await fs.load_or_mint_session() is None
