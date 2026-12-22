"""Clean-up page: act on hide suggestions and list hidden images (ADR 0034)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from core.auth import require_role
from core.database import get_db
from core.events import EventType, emit_safe
from services import hide_suggestions

_member = require_role("member")
router = APIRouter(tags=["cleanup"])

_MIN_SCORE = Query(default=0.9, ge=0, le=1)
_ImageId = Annotated[int, Field(ge=1, le=2**63 - 1)]


class DecideRequest(BaseModel):
    hide_ids: list[_ImageId] = Field(default_factory=list, max_length=1000)
    keep_ids: list[_ImageId] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def validate_ids(self):
        if not self.hide_ids and not self.keep_ids:
            raise ValueError("Provide at least one id")
        if set(self.hide_ids) & set(self.keep_ids):
            raise ValueError("hide_ids and keep_ids must be disjoint")
        return self


class HideSuggestedRequest(BaseModel):
    min_score: float = Field(ge=0, le=1)
    suggested_before: AwareDatetime
    except_ids: list[_ImageId] = Field(default_factory=list, max_length=5000)


class UndoRequest(BaseModel):
    restore_ids: list[_ImageId] = Field(default_factory=list, max_length=1000)
    unkeep_ids: list[_ImageId] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def validate_ids(self):
        if not self.restore_ids and not self.unkeep_ids:
            raise ValueError("Provide at least one id")
        return self


async def _emit_updated(gallery_id: int, auth: dict) -> None:
    """Lets open gallery pages reload their image grid."""
    await emit_safe(
        EventType.GALLERY_UPDATED, actor_user_id=auth["user_id"], resource_type="gallery", resource_id=gallery_id
    )


@router.get("/summary")
async def get_summary(
    min_score: float = _MIN_SCORE,
    auth: dict = Depends(_member),
    db: AsyncSession = Depends(get_db),
):
    return await hide_suggestions.summary(db, auth, min_score)


@router.get("/galleries")
async def get_galleries(
    min_score: float = _MIN_SCORE,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    auth: dict = Depends(_member),
    db: AsyncSession = Depends(get_db),
):
    return await hide_suggestions.suggested_galleries(db, auth, min_score, offset=offset, limit=limit)


@router.get("/galleries/{gallery_id}/images")
async def get_gallery_images(
    gallery_id: int,
    min_score: float = _MIN_SCORE,
    limit: int = Query(default=200, ge=1, le=1000),
    auth: dict = Depends(_member),
    db: AsyncSession = Depends(get_db),
):
    return await hide_suggestions.suggested_images(db, auth, gallery_id, min_score, limit=limit)


@router.get("/galleries/{gallery_id}/image-ids")
async def get_gallery_image_ids(
    gallery_id: int,
    min_score: float = _MIN_SCORE,
    auth: dict = Depends(_member),
    db: AsyncSession = Depends(get_db),
):
    return await hide_suggestions.suggested_image_ids(db, auth, gallery_id, min_score)


@router.post("/galleries/{gallery_id}/decide")
async def decide(
    gallery_id: int,
    body: DecideRequest,
    auth: dict = Depends(_member),
    db: AsyncSession = Depends(get_db),
):
    result = await hide_suggestions.decide(db, auth, gallery_id, body.hide_ids, body.keep_ids)
    if result["hidden_ids"]:
        await _emit_updated(gallery_id, auth)
    return result


@router.post("/galleries/{gallery_id}/hide-suggested")
async def hide_suggested(
    gallery_id: int,
    body: HideSuggestedRequest,
    auth: dict = Depends(_member),
    db: AsyncSession = Depends(get_db),
):
    """One gallery of the "hide all" button."""
    result = await hide_suggestions.hide_suggested(
        db,
        auth,
        gallery_id,
        min_score=body.min_score,
        suggested_before=body.suggested_before,
        except_ids=body.except_ids,
    )
    if result["hidden_ids"]:
        await _emit_updated(gallery_id, auth)
    return result


@router.post("/galleries/{gallery_id}/undo")
async def undo(
    gallery_id: int,
    body: UndoRequest,
    auth: dict = Depends(_member),
    db: AsyncSession = Depends(get_db),
):
    result = await hide_suggestions.undo(db, auth, gallery_id, body.restore_ids, body.unkeep_ids)
    if result["restored"]:
        await _emit_updated(gallery_id, auth)
    return result


@router.get("/hidden")
async def get_hidden(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    auth: dict = Depends(_member),
    db: AsyncSession = Depends(get_db),
):
    return await hide_suggestions.hidden_galleries(db, auth, offset=offset, limit=limit)
