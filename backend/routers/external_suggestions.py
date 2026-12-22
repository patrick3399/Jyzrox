"""External API: hide suggestions from outside programs (ADR 0034).

The only endpoints a ``suggestions``-scoped token may call.
"""

from fastapi import APIRouter, Depends, Query
from fastapi import Path as PathParam
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from core.database import async_session
from services import hide_suggestions
from services.external_auth import verify_suggestion_token, verify_suggestion_token_for_thumbnail

router = APIRouter(prefix="/suggestions")

_MAX_ID = 2**63 - 1


class SuggestionItem(BaseModel):
    image_id: int = Field(ge=1, le=_MAX_ID)
    score: float | None = Field(ge=0, le=1)  # null withdraws
    reason: str | None = Field(default=None, max_length=200)
    # The content the provider looked at; the item is ignored if the image has changed since.
    blob_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str | None) -> str | None:
        return (hide_suggestions.clean_text(value) or None) if value is not None else None


class SuggestionBatch(BaseModel):
    provider: str = Field(min_length=1, max_length=64)
    items: list[SuggestionItem] = Field(min_length=1, max_length=1000)

    @field_validator("provider")
    @classmethod
    def clean_provider(cls, value: str) -> str:
        value = hide_suggestions.clean_text(value)
        if not value:
            raise ValueError("provider must contain printable characters")
        return value


@router.get("/images")
async def list_images(
    after_id: int = Query(default=0, ge=0, le=_MAX_ID),
    limit: int = Query(default=500, ge=1, le=1000),
    source: list[str] | None = Query(default=None),
    token_data: dict = Depends(verify_suggestion_token),
):
    """Decisions on active and hidden images, keyset-paged by image id."""
    async with async_session() as session:
        return await hide_suggestions.list_decisions(
            session, token_data, after_id=after_id, limit=limit, sources=source
        )


@router.get("/images/{image_id}/thumbnail")
async def get_thumbnail(
    image_id: int = PathParam(ge=1, le=_MAX_ID),
    token_data: dict = Depends(verify_suggestion_token_for_thumbnail),
):
    """The 360px WebP thumbnail of one image."""
    async with async_session() as session:
        path = await hide_suggestions.thumbnail_path(session, token_data, image_id)
    return FileResponse(str(path), media_type="image/webp")


@router.post("")
async def post_suggestions(body: SuggestionBatch, token_data: dict = Depends(verify_suggestion_token)):
    """Store or withdraw suggestions. Never changes an image."""
    async with async_session() as session:
        return await hide_suggestions.apply_suggestions(
            session, token_data, body.provider, [item.model_dump() for item in body.items]
        )
