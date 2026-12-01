"""Authenticated, PoP-verified Fanbox session, linked through a browser-assisted login.

Fanbox login is pixiv OAuth, and pixiv's ``select_account`` consent page cannot be
passed by server-side requests, so the login is split:

1. ``begin_login`` starts ``www.fanbox.cc/auth/start`` server-side. Fanbox keeps the
   OAuth state and PKCE verifier on the guest FANBOXSESSID it issues, so that guest
   cookie jar goes back to the caller as an opaque ``pending`` token together with
   the pixiv authorize URL.
2. The user opens the authorize URL in a browser logged in to pixiv. The browser's
   own ``/auth/callback`` request lacks the guest session, Fanbox rejects it, and the
   one-time code stays unused.
3. ``complete_login`` replays the pasted callback URL with the guest session. Fanbox
   exchanges the code and issues an authenticated session that was never bound to a
   key, so Jyzrox registers its own P-256 key (``pop.registerKey``) and stores
   ``{sessid, key_pem}`` as the ``fanbox`` credential.

``api_get`` re-signs a challenge (``pop.verifySignature``) whenever Fanbox answers
``pop_signature_required``. There is no server-side re-login: an expired session
surfaces as an auth halt and the user links Fanbox again.
"""

import base64
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from html import unescape
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from core.client_identity import browser_headers
from plugins.builtin.fanbox.source import _api_headers
from services.browser_http import browser_client
from services.credential import get_credential, set_credential

logger = logging.getLogger(__name__)

FANBOX_ORIGIN = "https://www.fanbox.cc"
_API = "https://api.fanbox.cc"
CREDENTIAL_SOURCE = "fanbox"
_CALLBACK_HOST = "www.fanbox.cc"
_CALLBACK_PATH = "/auth/callback"
_MAX_REDIRECTS = 8
_COOKIE_FIELDS = ("name", "value", "domain", "path")
_POP_ERRORS = frozenset({"pop_signature_required", "pop_key_registration_required"})
_META_RE = re.compile(r"name=\"metadata\" content='([^']*)'")


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _sign_challenge(key: ec.EllipticCurvePrivateKey, challenge: str) -> str:
    der = key.sign(challenge.encode("latin-1"), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _jwk(key: ec.EllipticCurvePrivateKey) -> dict:
    n = key.public_key().public_numbers()
    return {
        "crv": "P-256",
        "ext": True,
        "key_ops": ["verify"],
        "kty": "EC",
        "x": _b64u(n.x.to_bytes(32, "big")),
        "y": _b64u(n.y.to_bytes(32, "big")),
    }


def _dump_key(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _load_key(pem: str) -> ec.EllipticCurvePrivateKey:
    return serialization.load_pem_private_key(pem.encode(), password=None)


@dataclass
class FanboxSession:
    cookies: dict[str, str]
    csrf_token: str
    key: ec.EllipticCurvePrivateKey

    def sign(self, challenge: str) -> str:
        return _sign_challenge(self.key, challenge)


def _api_error(response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    err = body.get("error") if isinstance(body, dict) else None
    return err if isinstance(err, str) else None


class FanboxLoginError(Exception):
    """A user-facing reason the browser-assisted login could not complete."""


@dataclass(frozen=True)
class FanboxLogin:
    user_id: str
    name: str


def session_from_credential(value: dict | str | None) -> FanboxSession | None:
    """Parse a stored ``{sessid, key_pem}`` blob; anything else (legacy cookie) -> None."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    if not isinstance(value, dict):
        return None
    sessid, pem = value.get("sessid"), value.get("key_pem")
    if not isinstance(sessid, str) or not sessid or not isinstance(pem, str):
        return None
    try:
        key = _load_key(pem)
    except ValueError, TypeError:
        return None
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        return None
    return FanboxSession(cookies={"FANBOXSESSID": sessid}, csrf_token="", key=key)


async def load_session() -> FanboxSession | None:
    return session_from_credential(await get_credential(CREDENTIAL_SOURCE))


async def resolve_cookies_and_session(credentials) -> tuple[dict[str, str] | None, FanboxSession | None, bool]:
    """``(cookies, session, auth_required)`` for the plugin's stored credential."""
    session = session_from_credential(credentials)
    if session is None:
        return None, None, True
    return session.cookies, session, False


async def _store(session: FanboxSession, *, account: str | None = None) -> None:
    await set_credential(
        CREDENTIAL_SOURCE,
        json.dumps(
            {
                "sessid": session.cookies["FANBOXSESSID"],
                "key_pem": _dump_key(session.key),
                "minted_at": datetime.now(UTC).isoformat(),
            }
        ),
        "minted_session",
        account=account,
    )


async def _fetch_meta(client) -> tuple[str, str | None, str | None]:
    """Return (csrfToken, userId, name) from the Fanbox SPA bootstrap metadata."""
    r = await client.get(f"{FANBOX_ORIGIN}/", headers=browser_headers("document", site="none"))
    m = _META_RE.search(r.text)
    if not m:
        return "", None, None
    try:
        md = json.loads(unescape(m.group(1)))
    except json.JSONDecodeError:
        return "", None, None
    user = md.get("context", {}).get("user", {})
    return md.get("csrfToken", ""), user.get("userId"), user.get("name")


def _pop_headers(csrf: str) -> dict[str, str]:
    h = _api_headers()
    h["X-CSRF-Token"] = csrf
    h["Content-Type"] = "application/json"
    return h


def _encode_pending(state: str, cookies: list[dict[str, str]]) -> str:
    return _b64u(json.dumps({"state": state, "cookies": cookies}).encode())


def _decode_pending(pending: str) -> tuple[str, list[dict[str, str]]]:
    invalid = FanboxLoginError("The login attempt is invalid; get a new login URL")
    try:
        data = json.loads(base64.urlsafe_b64decode(pending + "=" * (-len(pending) % 4)))
        state, cookies = data["state"], data["cookies"]
    except (ValueError, KeyError, TypeError) as exc:
        raise invalid from exc
    if not isinstance(state, str) or not state or not isinstance(cookies, list):
        raise invalid
    clean = []
    for ck in cookies:
        if not isinstance(ck, dict) or not all(isinstance(ck.get(k), str) for k in _COOKIE_FIELDS):
            raise invalid
        if not ck["domain"].lstrip(".").endswith("fanbox.cc"):
            raise invalid
        clean.append({k: ck[k] for k in _COOKIE_FIELDS})
    return state, clean


def _parse_callback(callback_url: str) -> tuple[str, str]:
    parsed = urlparse(callback_url.strip())
    if parsed.scheme != "https" or parsed.hostname != _CALLBACK_HOST or parsed.path != _CALLBACK_PATH:
        raise FanboxLoginError("Paste the https://www.fanbox.cc/auth/callback?... URL from the Network tab")
    qs = parse_qs(parsed.query)
    code, state = (qs.get("code") or [""])[0], (qs.get("state") or [""])[0]
    if not code or not state:
        raise FanboxLoginError("The callback URL is missing its code or state")
    return code, state


async def begin_login() -> tuple[str, str]:
    """Start the Fanbox OAuth; returns ``(authorize_url, pending)``."""
    async with browser_client(follow_redirects=False, timeout=45) as client:
        resp = await client.get(f"{FANBOX_ORIGIN}/auth/start", headers=browser_headers("document", site="none"))
        location = resp.headers.get("location") or ""
        cookies = [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path} for c in client.cookies.jar]
    state = (parse_qs(urlparse(location).query).get("state") or [""])[0]
    if (
        not location.startswith("https://oauth.secure.pixiv.net/")
        or not state
        or not any(c["name"] == "FANBOXSESSID" for c in cookies)
    ):
        raise FanboxLoginError(f"Fanbox did not start a login (HTTP {resp.status_code})")
    return location, _encode_pending(state, cookies)


async def complete_login(callback_url: str, pending: str, *, account: str | None = None) -> FanboxLogin:
    """Replay the pasted callback with the guest session, register our key, store the session."""
    code, state = _parse_callback(callback_url)
    expected_state, cookies = _decode_pending(pending)
    if state != expected_state:
        raise FanboxLoginError("This callback belongs to a different login URL; get a new URL and try again")
    async with browser_client(follow_redirects=False, timeout=45) as client:
        for c in cookies:
            client.cookies.set(c["name"], c["value"], domain=c["domain"], path=c["path"])
        url = f"{FANBOX_ORIGIN}{_CALLBACK_PATH}?{urlencode({'state': state, 'code': code})}"
        site = "cross-site"
        for _ in range(_MAX_REDIRECTS):
            resp = await client.get(url, headers=browser_headers("document", site=site))
            location = resp.headers.get("location")
            if not location:
                break
            nxt = urljoin(url, location)
            if urlparse(nxt).hostname != _CALLBACK_HOST:
                break  # never follow the login off www.fanbox.cc
            url, site = nxt, "same-origin"
        csrf, uid, name = await _fetch_meta(client)
        sessid = client.cookies.get("FANBOXSESSID")
        if not uid or not sessid:
            raise FanboxLoginError(
                "Fanbox did not accept the code. Codes expire within about a minute: "
                "get a new login URL and paste the callback right away"
            )
        key = await _register_key(client, csrf)
    session = FanboxSession(cookies={"FANBOXSESSID": sessid}, csrf_token=csrf, key=key)
    await _store(session, account=account)
    logger.info("[fanbox_session] linked a Fanbox session for pixiv user %s", uid)
    return FanboxLogin(user_id=str(uid), name=str(name or uid))


async def _register_key(client, csrf: str) -> ec.EllipticCurvePrivateKey:
    key = ec.generate_private_key(ec.SECP256R1())
    headers = _pop_headers(csrf)
    resp = await client.post(f"{_API}/pop.createChallenge", headers=headers, content=b"{}")
    try:
        challenge = (resp.json().get("body") or {}).get("challenge")
    except ValueError:
        challenge = None
    if not challenge:
        raise FanboxLoginError(f"Fanbox did not issue a key challenge (HTTP {resp.status_code})")
    payload = {"publicKey": _jwk(key), "signature": _sign_challenge(key, challenge), "returnTo": f"{FANBOX_ORIGIN}/"}
    reg = await client.post(f"{_API}/pop.registerKey", headers=headers, content=json.dumps(payload).encode())
    if reg.status_code != 200:
        raise FanboxLoginError(f"Fanbox refused the device key (HTTP {reg.status_code})")
    return key


async def _reverify(client, session: FanboxSession) -> bool:
    csrf = session.csrf_token or (await _fetch_meta(client))[0]
    if not csrf:
        return False
    headers = _pop_headers(csrf)
    challenge_resp = await client.post(f"{_API}/pop.createChallenge", headers=headers, content=b"{}")
    challenge = (challenge_resp.json().get("body") or {}).get("challenge")
    if not challenge:
        return False
    r = await client.post(
        f"{_API}/pop.verifySignature",
        headers=headers,
        content=json.dumps({"signature": session.sign(challenge), "returnTo": f"{FANBOX_ORIGIN}/"}).encode(),
    )
    return r.status_code == 200


async def api_get(client, session: FanboxSession | None, url: str, *, params=None):
    """GET an api.fanbox.cc endpoint, re-verifying PoP once on demand.

    On ``pop_signature_required`` the stored key signs a fresh challenge via
    ``verifySignature`` and the request is retried once.
    ``session is None`` is tolerated: the GET is issued as-is, leaving the plugin's PoP-403 ->
    auth-halt mapping to handle it.
    """
    r = await client.get(url, params=params, headers=_api_headers())
    if session is not None and r.status_code == 403 and _api_error(r) in _POP_ERRORS:
        if await _reverify(client, session):
            r = await client.get(url, params=params, headers=_api_headers())
    return r
