"""Mint and maintain an authenticated, PoP-verified Fanbox session.

Fanbox login is pixiv OAuth. A session minted server-side from the pixiv
PHPSESSID has no browser proof-of-possession key, so Fanbox serves it only once
we register our own P-256 key (``pop.registerKey``) and re-sign a challenge
(``pop.verifySignature``) whenever it later answers ``pop_signature_required``.

The shared pixiv PHPSESSID is stored under source ``pixiv_web``; the derived
``{FANBOXSESSID, private key}`` is cached under source ``fanbox_session`` so it
is decoupled from the user-facing ``fanbox`` credential (a manual FANBOXSESSID
override, if any) and from the pixiv refresh-token path.
"""

import base64
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from html import unescape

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
_PHPSESSID_SOURCE = "pixiv_web"
_CACHE_SOURCE = "fanbox_session"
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


async def _read_cached() -> FanboxSession | None:
    blob = await get_credential(_CACHE_SOURCE)
    if not blob:
        return None
    try:
        data = json.loads(blob)
        return FanboxSession(
            cookies={"FANBOXSESSID": str(data["sessid"])},
            csrf_token="",
            key=_load_key(data["key_pem"]),
        )
    except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
        logger.warning("[fanbox_session] cached session unreadable, will re-mint: %s", exc)
        return None


async def _store(session: FanboxSession) -> None:
    await set_credential(
        _CACHE_SOURCE,
        json.dumps(
            {
                "sessid": session.cookies["FANBOXSESSID"],
                "key_pem": _dump_key(session.key),
                "minted_at": datetime.now(UTC).isoformat(),
            }
        ),
        "minted_session",
    )


async def _fetch_meta(client) -> tuple[str, str | None]:
    """Return (csrfToken, userId) from the Fanbox SPA bootstrap metadata."""
    r = await client.get(f"{FANBOX_ORIGIN}/", headers=browser_headers("document", site="none"))
    m = _META_RE.search(r.text)
    if not m:
        return "", None
    try:
        md = json.loads(unescape(m.group(1)))
    except json.JSONDecodeError:
        return "", None
    return md.get("csrfToken", ""), md.get("context", {}).get("user", {}).get("userId")


def _pop_headers(csrf: str) -> dict[str, str]:
    h = _api_headers()
    h["X-CSRF-Token"] = csrf
    h["Content-Type"] = "application/json"
    return h


async def _mint() -> FanboxSession | None:
    """Drive pixiv OAuth to an authenticated Fanbox session and register our key."""
    phpsessid = await get_credential(_PHPSESSID_SOURCE)
    if not phpsessid:
        return None
    key = ec.generate_private_key(ec.SECP256R1())
    # Follow the auth/start -> pixiv OAuth -> callback chain by hand: curl_cffi
    # does not re-attach the .pixiv.net PHPSESSID across auto-followed
    # cross-subdomain hops, so the OAuth authorize would miss the login and
    # bounce to select_account, yielding an unauthenticated guest session.
    async with browser_client(follow_redirects=False, timeout=45) as client:
        client.cookies.set("PHPSESSID", phpsessid, domain=".pixiv.net", path="/")
        url = f"{FANBOX_ORIGIN}/auth/start"
        for _ in range(10):
            resp = await client.get(url, headers=browser_headers("document", site="none"))
            location = resp.headers.get("location")
            if not location:
                break
            host = url.split("/")[2]
            url = location if location.startswith("http") else f"https://{host}{location}"
        sessid = client.cookies.get("FANBOXSESSID")
        csrf, uid = await _fetch_meta(client)
        if not sessid or not uid:
            logger.warning("[fanbox_session] PHPSESSID did not authenticate Fanbox (uid=%s)", uid)
            return None
        headers = _pop_headers(csrf)
        challenge_resp = await client.post(f"{_API}/pop.createChallenge", headers=headers, content=b"{}")
        challenge = (challenge_resp.json().get("body") or {}).get("challenge")
        if not challenge:
            logger.warning("[fanbox_session] createChallenge failed: %s", challenge_resp.status_code)
            return None
        payload = {
            "publicKey": _jwk(key),
            "signature": _sign_challenge(key, challenge),
            "returnTo": f"{FANBOX_ORIGIN}/",
        }
        reg = await client.post(f"{_API}/pop.registerKey", headers=headers, content=json.dumps(payload).encode())
        if reg.status_code != 200:
            logger.warning("[fanbox_session] registerKey failed: %s %s", reg.status_code, reg.text[:120])
            return None
        session = FanboxSession(cookies={"FANBOXSESSID": sessid}, csrf_token=csrf, key=key)
    await _store(session)
    logger.info("[fanbox_session] minted and registered a Fanbox session for pixiv user %s", uid)
    return session


async def load_or_mint_session(*, force_remint: bool = False) -> FanboxSession | None:
    """Return a ready Fanbox session, minting and caching as needed.

    None when no pixiv PHPSESSID is configured or minting fails (e.g. the
    PHPSESSID has expired), which the caller maps to an auth halt.
    """
    if not force_remint:
        cached = await _read_cached()
        if cached is not None:
            return cached
    return await _mint()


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
    ``verifySignature`` and the request is retried once. With ``session is None``
    (a manual FANBOXSESSID override) the GET is issued as-is, leaving the
    plugin's existing PoP-403 → auth-halt mapping to handle it.
    """
    r = await client.get(url, params=params, headers=_api_headers())
    if session is not None and r.status_code == 403 and _api_error(r) in _POP_ERRORS:
        if await _reverify(client, session):
            r = await client.get(url, params=params, headers=_api_headers())
    return r


async def resolve_cookies_and_session(credentials):
    """Resolve Fanbox request cookies: a manual FANBOXSESSID, else a minted session.

    Returns ``(cookies, session, auth_required)``. ``cookies`` is None and
    ``auth_required`` True when neither a manual cookie nor a mintable session
    (pixiv PHPSESSID) is available.
    """
    from plugins.builtin.fanbox.source import _cookies

    manual = _cookies(credentials)
    if manual:
        return manual, None, False
    session = await load_or_mint_session()
    if session is None:
        return None, None, True
    return session.cookies, session, False
