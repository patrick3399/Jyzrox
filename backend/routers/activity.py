"""Activity log endpoints (admin only, ADR 0031)."""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from core.auth import require_role
from core.database import async_session
from services.activity_query import ActivityFilters, fetch_activity
from services.settings_store import get_int_setting, set_string_setting

router = APIRouter(tags=["activity"])
_admin = require_role("admin")

_RETENTION_KEY = "setting:activity_retention_days"
_RETENTION_DEFAULT = 180


class RetentionPatch(BaseModel):
    days: int = Field(ge=7, le=3650)


@router.get("/")
async def list_activity(
    user_id: int | None = Query(default=None, ge=1),
    action: str | None = Query(default=None, max_length=64),
    kind: Literal["event", "http"] | None = None,
    actor_kind: Literal["user", "system"] | None = None,
    outcome: Literal["ok", "failed", "denied"] | None = None,
    request_id: str | None = Query(default=None, max_length=64),
    resource_type: str | None = Query(default=None, max_length=50),
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=100, ge=1, le=500),
    _: dict = Depends(_admin),
):
    filters = ActivityFilters(
        user_id=user_id,
        action_prefix=action,
        kind=kind,
        actor_kind=actor_kind,
        outcome=outcome,
        request_id=request_id,
        resource_type=resource_type,
        before_id=before_id,
        limit=limit,
    )
    async with async_session() as session:
        items = await fetch_activity(session, filters)
    return {"items": items, "next_before_id": items[-1]["id"] if len(items) == limit else None}


@router.get("/retention")
async def get_retention(_: dict = Depends(_admin)):
    return {"days": await get_int_setting(_RETENTION_KEY, _RETENTION_DEFAULT)}


@router.patch("/retention")
async def patch_retention(req: RetentionPatch, _: dict = Depends(_admin)):
    await set_string_setting(_RETENTION_KEY, str(req.days))
    return {"days": req.days}
