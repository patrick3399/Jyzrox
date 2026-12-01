"""Settings: Pixiv credentials."""

import base64
import hashlib
import logging
import secrets
import urllib.parse

import httpx
from fastapi import APIRouter, Depends, HTTPException

from core.auth import require_role
from core.client_identity import pixiv_app_token_headers
from core.config import settings as app_settings
from services.credential import set_credential
from services.settings_schemas import (
    PixivOAuthCallbackRequest,
    PixivTokenRequest,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_admin = require_role("admin")
_member = require_role("member")


@router.post("/credentials/pixiv")
async def set_pixiv_credentials(
    req: PixivTokenRequest,
    _: dict = Depends(_admin),
):
    """Save Pixiv refresh_token after verifying it via pixivpy3."""
    try:
        import asyncio as _asyncio

        from services.pixiv_client import new_app_api

        api = new_app_api()
        await _asyncio.to_thread(api.auth, refresh_token=req.refresh_token)
        detail = await _asyncio.to_thread(api.user_detail, api.user_id)
        username = detail.user.name
    except (ImportError, AttributeError, ValueError, OSError) as exc:
        logger.error("Pixiv auth failed: %s", exc)
        raise HTTPException(status_code=400, detail=f"Pixiv auth failed: {exc}")

    await set_credential("pixiv", req.refresh_token, "oauth_token", account=req.account)
    return {"status": "ok", "username": username}


@router.get("/credentials/pixiv/oauth-url")
async def get_pixiv_oauth_url(_: dict = Depends(_admin)):
    """Generate PKCE verifier and the Pixiv mobile-login authorization URL.

    This must be the app-api ``web/v1/login`` endpoint (the one the pixiv
    Android app's WebView opens), not ``accounts.pixiv.net/login``. The latter
    is not an OAuth authorize endpoint: for an already-authenticated browser it
    just 302s back to ``www.pixiv.net`` and never issues an authorization code,
    so the paste-the-callback step could never succeed. Opening this URL in a
    logged-in browser lets the user clear Pixiv's ``select_account`` consent
    page (which pure server-side requests cannot) and lands on
    ``pixiv://…?code=…`` for them to paste back.
    """
    code_verifier = secrets.token_urlsafe(32)
    code_challenge_bytes = hashlib.sha256(code_verifier.encode("utf-8")).digest()
    code_challenge = base64.urlsafe_b64encode(code_challenge_bytes).decode("utf-8").rstrip("=")

    auth_url = (
        f"https://app-api.pixiv.net/web/v1/login"
        f"?code_challenge={code_challenge}"
        f"&code_challenge_method=S256"
        f"&client=pixiv-android"
    )
    return {"url": auth_url, "code_verifier": code_verifier}


@router.post("/credentials/pixiv/oauth-callback")
async def pixiv_oauth_callback(
    req: PixivOAuthCallbackRequest,
    _: dict = Depends(_admin),
):
    """Exchange authorization code for refresh token."""
    client_id = app_settings.pixiv_client_id
    client_secret = app_settings.pixiv_client_secret

    # Accept either the bare authorization code or the full pixiv://…?code=…
    # (or https callback) URL the browser lands on, and pull the code out.
    code = req.code
    if "code=" in code:
        parsed = urllib.parse.urlparse(code)
        qs = urllib.parse.parse_qs(parsed.query)
        if "code" in qs:
            code = qs["code"][0]

    try:
        data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": req.code_verifier,
            "grant_type": "authorization_code",
            "redirect_uri": "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback",
            "include_policy": "true",
        }
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                "https://oauth.secure.pixiv.net/auth/token", data=data, headers=pixiv_app_token_headers()
            )
            if resp.status_code != 200:
                logger.error(
                    "[pixiv oauth-callback] token exchange %s (code_len=%d verifier_len=%d): %s",
                    resp.status_code,
                    len(code),
                    len(req.code_verifier or ""),
                    resp.text[:500],
                )
            resp.raise_for_status()
            token_data = resp.json()
            refresh_token = token_data.get("refresh_token")
            username = token_data.get("user", {}).get("name", "Unknown")

            if not refresh_token:
                raise ValueError("No refresh token in response")

    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Pixiv OAuth failed: {exc}")

    await set_credential("pixiv", refresh_token, "oauth_token", account=req.account)
    return {"status": "ok", "username": username}


# ── SauceNAO ─────────────────────────────────────────────────────────
