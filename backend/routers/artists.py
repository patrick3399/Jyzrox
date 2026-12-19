"""Artist following management endpoints — backed by subscriptions table."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import and_, delete, desc, or_, select, update
from sqlalchemy import func as sa_func
from sqlalchemy.dialects.postgresql import insert as pg_insert

import core.queue
from core.auth import gallery_access_filter, require_auth
from core.database import async_session
from core.errors import api_error, parse_accept_language
from core.gallery_helpers import build_cover_map
from core.utils import normalize_subscription_url
from db.models import DownloadJob, Gallery, Subscription
from services.download_mode import find_account_subscription
from services.download_policy import normalize_download_options
from services.library_helpers import account_gallery_title, artist_display_name
from services.url_identity import account_gallery_key, artist_key_for_url

logger = logging.getLogger(__name__)
router = APIRouter(tags=["artists"])


def _raw_artist_id(source: str, artist_id: str) -> str:
    """The account part of a library artist key (``pixiv:4270386`` -> ``4270386``)."""
    return artist_id.split(":", 1)[1] if artist_id.startswith(f"{source}:") else artist_id


def _artist_url(source: str, raw_artist_id: str) -> str | None:
    """The site URL of an artist's account, or None when the source has no site
    to follow (a local folder, a site without an account URL)."""
    from services.site_catalog import get_site_config

    cfg = get_site_config(source)
    if cfg.artist_url_tpl:
        return cfg.artist_url_tpl.format(raw_artist_id)
    if cfg.domain:
        return f"https://{cfg.domain}/{raw_artist_id}"
    return None


class FollowArtistRequest(BaseModel):
    source: str
    artist_id: str
    artist_name: str | None = None
    artist_avatar: str | None = None
    auto_download: bool = False


class PatchFollowRequest(BaseModel):
    auto_download: bool | None = None
    artist_name: str | None = None
    artist_avatar: str | None = None


def _artist_key_from_gallery(gallery: Gallery | None) -> str:
    """Return the library artist key for a gallery-backed subscription."""
    if not gallery:
        return ""
    if gallery.artist_id:
        return gallery.artist_id
    if gallery.source and gallery.source_id:
        return f"{gallery.source}:{gallery.source_id}"
    return ""


def _artist_key_for_subscription(sub: Subscription, gallery: Gallery | None) -> str:
    """The library artist key the artist pages use, not the subscription's bare account."""
    key = _artist_key_from_gallery(gallery)
    if key:
        return key
    key = artist_key_for_url(sub.url) if sub.url else None
    if key:
        return key
    if sub.source and sub.source_id:
        return f"{sub.source}:{sub.source_id}"
    return sub.source_id or ""


def _subscription_artist_clause(user_id: int, source: str, artist_id: str):
    raw_artist_id = _raw_artist_id(source, artist_id)
    subscription_ids = [artist_id, raw_artist_id]
    # A subscription stores its account gallery's source_id, which need not be
    # the raw artist id (a Pixiv author ``pixiv:{id}`` is the account ``user:{id}``).
    artist_url = _artist_url(source, raw_artist_id)
    account_key = account_gallery_key(artist_url) if artist_url else None
    if account_key is not None and account_key[0] == source:
        subscription_ids.append(account_key[1])
    linked_urls = select(Gallery.source_url).where(
        Gallery.source_url.is_not(None),
        or_(
            Gallery.artist_id == artist_id,
            and_(
                Gallery.source == source,
                Gallery.source_id == raw_artist_id,
            ),
        ),
    )
    return and_(
        Subscription.user_id == user_id,
        Subscription.source == source,
        or_(
            Subscription.source_id.in_(subscription_ids),
            Subscription.url.in_(linked_urls),
        ),
    )


@router.get("/followed")
async def list_followed(
    source: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    auth: dict = Depends(require_auth),
):
    """List followed artists for the current user."""
    user_id = auth["user_id"]
    async with async_session() as session:
        query = select(Subscription).where(Subscription.user_id == user_id)
        if source:
            query = query.where(Subscription.source == source)
        query = query.order_by(Subscription.created_at.desc()).offset(offset).limit(limit)

        result = await session.execute(query)
        subs = result.scalars().all()

        gallery_by_sub_id: dict[int, Gallery] = {}
        if subs:
            sub_ids = [s.id for s in subs]
            job_gallery_rows = (
                await session.execute(
                    select(DownloadJob.subscription_id, Gallery)
                    .join(Gallery, Gallery.id == DownloadJob.gallery_id)
                    .where(
                        DownloadJob.subscription_id.in_(sub_ids),
                        DownloadJob.gallery_id.is_not(None),
                        gallery_access_filter(auth),
                    )
                    .order_by(DownloadJob.subscription_id.asc(), desc(DownloadJob.created_at))
                )
            ).all()
            for sub_id, gallery in job_gallery_rows:
                gallery_by_sub_id.setdefault(sub_id, gallery)

            urls_missing_job_gallery = [s.url for s in subs if s.id not in gallery_by_sub_id]
            if urls_missing_job_gallery:
                source_url_rows = (
                    (
                        await session.execute(
                            select(Gallery)
                            .where(Gallery.source_url.in_(urls_missing_job_gallery), gallery_access_filter(auth))
                            .order_by(Gallery.source_url.asc(), desc(Gallery.added_at))
                        )
                    )
                    .scalars()
                    .all()
                )
                gallery_by_source_url: dict[str, Gallery] = {}
                for gallery in source_url_rows:
                    if gallery.source_url:
                        gallery_by_source_url.setdefault(gallery.source_url, gallery)
                for sub in subs:
                    if sub.id not in gallery_by_sub_id:
                        gallery = gallery_by_source_url.get(sub.url)
                        if gallery:
                            gallery_by_sub_id[sub.id] = gallery

        cover_map: dict[int, str] = {}
        if gallery_by_sub_id:
            galleries = list(gallery_by_sub_id.values())
            cover_map = await build_cover_map(
                session,
                [g.id for g in galleries],
                {g.id: g.source or "" for g in galleries},
            )

        count_q = select(sa_func.count(Subscription.id)).where(Subscription.user_id == user_id)
        if source:
            count_q = count_q.where(Subscription.source == source)
        total = (await session.execute(count_q)).scalar() or 0

    artists = []
    for sub in subs:
        gallery = gallery_by_sub_id.get(sub.id)
        artist_key = _artist_key_for_subscription(sub, gallery)
        if sub.name:
            artist_name = sub.name
        elif gallery:
            artist_name = artist_display_name(artist_key, gallery.uploader, account_gallery_title(gallery))
        else:
            artist_name = artist_display_name(artist_key, None) if artist_key else None
        artists.append(
            {
                "id": sub.id,
                "source": sub.source or (gallery.source if gallery else ""),
                "artist_id": artist_key,
                "artist_name": artist_name,
                "artist_avatar": sub.avatar_url,
                "cover_thumb": cover_map.get(gallery.id) if gallery else None,
                "last_checked_at": sub.last_checked_at.isoformat() if sub.last_checked_at else None,
                "last_illust_id": sub.last_item_id,
                "auto_download": sub.auto_download,
                "added_at": sub.created_at.isoformat() if sub.created_at else None,
            }
        )

    return {"artists": artists, "total": total}


@router.post("/follow")
async def follow_artist(
    req: FollowArtistRequest,
    auth: dict = Depends(require_auth),
    request: Request = None,
):
    """Follow an artist (creates a subscription).

    ``artist_id`` is the library artist key (``pixiv:4270386``) or the bare
    account; the subscription is made for the account's site URL.
    """
    user_id = auth["user_id"]
    locale = parse_accept_language(request.headers.get("accept-language")) if request else "en"
    raw_artist_id = _raw_artist_id(req.source, req.artist_id)
    artist_url = _artist_url(req.source, raw_artist_id)
    if artist_url is None:
        raise api_error(422, "invalid_request", locale)
    url = normalize_subscription_url(artist_url)
    try:
        download_options = await normalize_download_options(url, req.source, None)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid download options: {exc}") from exc
    account_key = account_gallery_key(url)
    source_id = account_key[1] if account_key is not None and account_key[0] == req.source else raw_artist_id

    async with async_session() as session:
        # Another spelling of this account is already followed: keep that one
        # rather than adding a second subscription for the same gallery.
        existing = await find_account_subscription(session, user_id, req.source, source_id)
        if existing is not None:
            existing.name = req.artist_name or existing.name
            if req.artist_avatar is not None:
                existing.avatar_url = req.artist_avatar
            existing.auto_download = req.auto_download
            existing.enabled = True
            existing.source_id = source_id
            await session.commit()
            return {"status": "ok", "id": existing.id}
        stmt = (
            pg_insert(Subscription)
            .values(
                user_id=user_id,
                url=url,
                name=req.artist_name,
                source=req.source,
                source_id=source_id,
                avatar_url=req.artist_avatar,
                auto_download=req.auto_download,
                download_options=download_options or {},
            )
            .on_conflict_do_update(
                constraint="subscriptions_user_id_url_key",
                set_={
                    "name": req.artist_name,
                    "avatar_url": req.artist_avatar,
                    "auto_download": req.auto_download,
                    "enabled": True,
                    "source_id": source_id,
                },
            )
            .returning(Subscription.id)
        )

        result = await session.execute(stmt)
        row = result.fetchone()
        await session.commit()

    return {"status": "ok", "id": row.id if row else None}


@router.delete("/follow/{artist_id}")
async def unfollow_artist(
    artist_id: str,
    source: str = Query(default="pixiv"),
    auth: dict = Depends(require_auth),
    request: Request = None,
):
    """Unfollow an artist (deletes the subscription)."""
    user_id = auth["user_id"]
    locale = parse_accept_language(request.headers.get("accept-language")) if request else "en"

    async with async_session() as session:
        result = await session.execute(
            delete(Subscription)
            .where(_subscription_artist_clause(user_id, source, artist_id))
            .returning(Subscription.id)
        )
        deleted = result.fetchone()
        await session.commit()

    if not deleted:
        raise api_error(404, "not_found", locale)
    return {"status": "ok"}


@router.patch("/follow/{artist_id}")
async def patch_follow(
    artist_id: str,
    req: PatchFollowRequest,
    source: str = Query(default="pixiv"),
    auth: dict = Depends(require_auth),
    request: Request = None,
):
    """Update follow settings (auto_download, name, avatar)."""
    user_id = auth["user_id"]
    locale = parse_accept_language(request.headers.get("accept-language")) if request else "en"

    updates = {}
    if req.auto_download is not None:
        updates["auto_download"] = req.auto_download
    if req.artist_name is not None:
        updates["name"] = req.artist_name
    if req.artist_avatar is not None:
        updates["avatar_url"] = req.artist_avatar

    if not updates:
        raise api_error(400, "invalid_request", locale)

    async with async_session() as session:
        result = await session.execute(
            update(Subscription)
            .where(_subscription_artist_clause(user_id, source, artist_id))
            .values(**updates)
            .returning(Subscription.id)
        )
        updated = result.fetchone()
        await session.commit()

    if not updated:
        raise api_error(404, "not_found", locale)
    return {"status": "ok"}


@router.post("/check-updates")
async def check_updates(
    auth: dict = Depends(require_auth),
):
    """Manually trigger update check for followed artists."""
    try:
        # Explicit _timeout: SAQ's default Job.timeout is 10s; per-user checks
        # sleep a randomized spacing between subs and easily exceed it.
        await core.queue.enqueue("check_followed_artists", _timeout=3600, user_id=auth["user_id"])
    except Exception as e:
        logger.error("Failed to enqueue check_followed_artists: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

    return {"status": "queued"}
