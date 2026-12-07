"""Settings: Fanbox browser-assisted login."""

import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException

from core.auth import require_role
from services.fanbox_session import FanboxLoginError, begin_login, complete_login
from services.settings_schemas import FanboxLoginCallbackRequest

logger = logging.getLogger(__name__)
router = APIRouter()
_admin = require_role("admin")


@router.get("/credentials/fanbox/login-url")
async def get_fanbox_login_url(_: dict = Depends(_admin)):
    """Start a Fanbox login: the pixiv authorize URL plus the guest-session token to send back."""
    try:
        url, pending = await begin_login()
    except FanboxLoginError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.warning("[fanbox login] auth/start failed: %s", exc)
        raise HTTPException(status_code=502, detail="Fanbox is unreachable") from exc
    return {"url": url, "pending": pending}


@router.post("/credentials/fanbox/login-callback")
async def fanbox_login_callback(req: FanboxLoginCallbackRequest, _: dict = Depends(_admin)):
    """Finish the login from the pasted callback URL and store the linked session."""
    try:
        login = await complete_login(req.callback_url, req.pending, account=req.account)
    except FanboxLoginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.warning("[fanbox login] callback failed: %s", exc)
        raise HTTPException(status_code=502, detail="Fanbox is unreachable") from exc
    return {"status": "ok", "username": login.name}
