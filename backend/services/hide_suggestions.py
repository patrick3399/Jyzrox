"""Hide suggestions and the clean-up page (ADR 0034).

An outside program posts "this image could be hidden"; only a user hides.
A suggestion or a keep counts only while its ``blob_sha256`` equals the
image's current one, because a source may replace an image's content.

Every query is limited to galleries the caller may edit and that are not in the
trash (``core.auth.gallery_write_filter``).
"""

from __future__ import annotations

import asyncio
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import REAL, and_, case, cast, delete, exists, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from core.auth import gallery_access_filter, gallery_write_filter, has_gallery_write_access
from core.gallery_helpers import image_not_excluded_clause
from db.models import Blob, Gallery, HideSuggestion, Image, ImageKeep
from services.cas import existing_base_thumbs, image_file_url, thumb_dir, thumb_srcset, thumb_url
from services.library_image_visibility import active_image_count, hide_image_rows, restore_image_rows

_HIDDEN = "user_hidden"


def clean_text(value: str) -> str:
    """Drop control, format, surrogate and unassigned characters from untrusted text."""
    return "".join(ch for ch in value if not unicodedata.category(ch).startswith("C")).strip()


def _upsert(db: AsyncSession, model, rows: list[dict[str, Any]], update_columns: tuple[str, ...]):
    insert_fn = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    stmt = insert_fn(model).values(rows)
    return stmt.on_conflict_do_update(
        index_elements=["image_id"], set_={name: stmt.excluded[name] for name in update_columns}
    )


def _keep_matches():
    return and_(ImageKeep.image_id == Image.id, ImageKeep.blob_sha256 == Image.blob_sha256)


def _suggestion_matches():
    return and_(HideSuggestion.image_id == Image.id, HideSuggestion.blob_sha256 == Image.blob_sha256)


# ── External API ──────────────────────────────────────────────────────


async def list_decisions(db: AsyncSession, auth: dict, *, after_id: int, limit: int, sources: list[str] | None) -> dict:
    """One keyset page of active and user-hidden images with what the user decided."""
    stmt = (
        select(
            Image.id,
            Image.gallery_id,
            Gallery.source,
            Image.blob_sha256,
            Blob.media_type,
            Image.visibility,
            Image.hidden_at,
            Image.added_at,
            ImageKeep.image_id.label("kept_id"),
            ImageKeep.decided_at,
            HideSuggestion.image_id.label("suggested_id"),
            HideSuggestion.hidden_in_bulk,
        )
        .join(Gallery, Gallery.id == Image.gallery_id)
        .join(Blob, Blob.sha256 == Image.blob_sha256)
        .outerjoin(ImageKeep, _keep_matches())
        .outerjoin(HideSuggestion, _suggestion_matches())
        .where(Image.id > after_id, Image.visibility.in_(("active", _HIDDEN)), gallery_write_filter(auth))
        .order_by(Image.id)
        .limit(limit + 1)
    )
    if sources:
        stmt = stmt.where(Gallery.source.in_(sources))
    rows = (await db.execute(stmt)).all()

    items = []
    for row in rows[:limit]:
        if row.visibility == _HIDDEN:
            decision, decided_at = "bulk_hidden" if row.hidden_in_bulk else "hidden", row.hidden_at
        elif row.kept_id is not None:
            decision, decided_at = "kept", row.decided_at
        else:
            decision, decided_at = "undecided", None
        items.append(
            {
                "image_id": row.id,
                "gallery_id": row.gallery_id,
                "source": row.source,
                "blob_sha256": row.blob_sha256,
                "media_type": row.media_type,
                "decision": decision,
                "decided_at": decided_at.isoformat() if decided_at else None,
                "added_at": row.added_at.isoformat() if row.added_at else None,
                "suggested": row.suggested_id is not None,
            }
        )
    return {"items": items, "next_after_id": items[-1]["image_id"] if len(rows) > limit else None}


async def thumbnail_path(db: AsyncSession, auth: dict, image_id: int) -> Path:
    """The 360px thumbnail of an image the token's user may edit, else 404."""
    sha = (
        await db.execute(
            select(Image.blob_sha256)
            .join(Gallery, Gallery.id == Image.gallery_id)
            .where(Image.id == image_id, Image.visibility.in_(("active", _HIDDEN)), gallery_write_filter(auth))
        )
    ).scalar_one_or_none()
    if sha:
        path = thumb_dir(sha) / "thumb_360.webp"
        if await asyncio.to_thread(path.is_file):
            return path
    raise HTTPException(status_code=404, detail="Thumbnail not found")


async def apply_suggestions(db: AsyncSession, auth: dict, provider: str, items: list[dict[str, Any]]) -> dict:
    """Store or withdraw suggestions. Never changes an image. Commits."""
    latest = {item["image_id"]: item for item in items}  # the last entry for an image wins
    images = {
        row.id: row
        for row in (
            await db.execute(
                select(
                    Image.id,
                    Image.visibility,
                    Image.blob_sha256,
                    ImageKeep.image_id.label("kept_id"),
                )
                .join(Gallery, Gallery.id == Image.gallery_id)
                .outerjoin(ImageKeep, _keep_matches())
                .where(Image.id.in_(list(latest)), gallery_write_filter(auth))
            )
        ).all()
    }

    now = datetime.now(UTC)
    upserts: list[dict[str, Any]] = []
    withdrawals: list[int] = []
    # Image id order, so two concurrent batches take their row locks alike.
    for image_id in sorted(latest):
        item = latest[image_id]
        row = images.get(image_id)
        if row is None:
            continue
        if item["blob_sha256"] is not None and item["blob_sha256"] != row.blob_sha256:
            continue  # the provider judged other content
        if item["score"] is None:
            # Removing a hint is harmless, whatever the image's state.
            withdrawals.append(image_id)
        elif row.visibility == "active" and row.blob_sha256 is not None and row.kept_id is None:
            upserts.append(
                {
                    "image_id": image_id,
                    "blob_sha256": row.blob_sha256,
                    "score": item["score"],
                    "reason": item["reason"],
                    "provider": provider,
                    "created_at": now,
                    "updated_at": now,
                }
            )

    withdrawn = 0
    if withdrawals:
        withdrawn = len(
            (
                await db.execute(
                    delete(HideSuggestion)
                    # The mark of a bulk hide must outlive a provider that scored the image earlier.
                    .where(HideSuggestion.image_id.in_(withdrawals), ~HideSuggestion.hidden_in_bulk)
                    .returning(HideSuggestion.image_id)
                )
            ).all()
        )
    if upserts:
        await db.execute(
            _upsert(db, HideSuggestion, upserts, ("blob_sha256", "score", "reason", "provider", "updated_at"))
        )
    await db.commit()
    return {"accepted": len(upserts), "withdrawn": withdrawn, "ignored": len(items) - len(upserts) - withdrawn}


# ── Clean-up page: suggestions ────────────────────────────────────────


def _proposed(stmt, auth: dict, min_score: float):
    """Restrict ``stmt`` to images currently proposed for hiding."""
    return (
        stmt.select_from(HideSuggestion)
        .join(Image, _suggestion_matches())
        .join(Gallery, Gallery.id == Image.gallery_id)
        .where(
            # Compare as REAL: a stored 0.9 is below the double 0.9.
            HideSuggestion.score >= cast(literal(min_score), REAL),
            Image.visibility == "active",
            image_not_excluded_clause(),
            ~exists(select(ImageKeep.image_id).where(_keep_matches())),
            gallery_write_filter(auth),
        )
    )


async def summary(db: AsyncSession, auth: dict, min_score: float) -> dict:
    as_of = datetime.now(UTC)
    suggested = (
        await db.execute(_proposed(select(func.count(), func.count(Image.gallery_id.distinct())), auth, min_score))
    ).one()
    hidden_images, reclaimable = await _hidden_totals(db, auth, as_of)
    return {
        "suggested_images": suggested[0],
        "suggested_galleries": suggested[1],
        "hidden_images": hidden_images,
        "hidden_reclaimable_bytes": reclaimable,
        "as_of": as_of.isoformat(),
    }


async def suggested_galleries(db: AsyncSession, auth: dict, min_score: float, *, offset: int, limit: int) -> dict:
    counts = (
        _proposed(select(Image.gallery_id.label("gallery_id"), func.count().label("n")), auth, min_score)
        .group_by(Image.gallery_id)
        .subquery()
    )
    total = (await db.execute(select(func.count()).select_from(counts))).scalar_one()
    rows = (
        await db.execute(
            select(Gallery.id, Gallery.source, Gallery.source_id, Gallery.title, counts.c.n)
            .join(counts, counts.c.gallery_id == Gallery.id)
            .order_by(counts.c.n.desc(), Gallery.id)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return {
        "total": total,
        "items": [
            {
                "gallery_id": row.id,
                "source": row.source,
                "source_id": row.source_id,
                "title": row.title,
                "count": row.n,
            }
            for row in rows
        ],
    }


async def load_editable_gallery(db: AsyncSession, gallery_id: int, auth: dict) -> Gallery:
    """404 when the gallery is not visible (or trashed), 403 when it is read-only."""
    gallery = (
        await db.execute(select(Gallery).where(Gallery.id == gallery_id, gallery_access_filter(auth)))
    ).scalar_one_or_none()
    if gallery is None:
        raise HTTPException(status_code=404, detail="Gallery not found")
    if not await has_gallery_write_access(db, gallery.id, gallery.created_by_user_id, auth):
        raise HTTPException(status_code=403, detail="Gallery write access is required")
    return gallery


async def suggested_image_ids(db: AsyncSession, auth: dict, gallery_id: int, min_score: float) -> dict:
    """Ids only, to mark images on the gallery page. Empty when the gallery is not editable."""
    ids = await db.scalars(_proposed(select(Image.id), auth, min_score).where(Image.gallery_id == gallery_id))
    return {"image_ids": sorted(ids)}


async def suggested_images(db: AsyncSession, auth: dict, gallery_id: int, min_score: float, *, limit: int) -> dict:
    gallery = await load_editable_gallery(db, gallery_id, auth)
    total = (
        await db.execute(_proposed(select(func.count()), auth, min_score).where(Image.gallery_id == gallery_id))
    ).scalar_one()
    rows = (
        await db.execute(
            _proposed(select(Image, HideSuggestion.score, HideSuggestion.reason), auth, min_score)
            .where(Image.gallery_id == gallery_id)
            .options(selectinload(Image.blob))
            .order_by(HideSuggestion.score.desc(), Image.id)
            .limit(limit)
        )
    ).all()
    thumbs = await existing_base_thumbs(image.blob_sha256 for image, _score, _reason in rows)
    items = []
    for image, score, reason in rows:
        blob = image.blob
        has_thumb = image.blob_sha256 in thumbs
        items.append(
            {
                "image_id": image.id,
                "page_num": image.page_num,
                "media_type": blob.media_type,
                "width": blob.width,
                "height": blob.height,
                "score": round(float(score), 6),
                "reason": reason,
                "thumb_path": thumb_url(blob.sha256) if has_thumb else None,
                "thumb_srcset": thumb_srcset(blob.sha256) if has_thumb else None,
                "file_path": image_file_url(blob, image.external_path),
            }
        )
    return {
        "gallery": {"source": gallery.source, "source_id": gallery.source_id, "title": gallery.title},
        "total": total,
        "items": items,
    }


async def decide(db: AsyncSession, auth: dict, gallery_id: int, hide_ids: list[int], keep_ids: list[int]) -> dict:
    """Hide some images and keep others in one transaction.

    Touches no blob row, so the blobs -> galleries lock order (BE-T24) is not
    involved; page compaction is the same ``hide_image_rows`` path the library
    hide endpoints use.
    """
    gallery = await load_editable_gallery(db, gallery_id, auth)
    images = (
        (
            await db.execute(
                select(Image)
                .where(
                    Image.gallery_id == gallery.id,
                    Image.id.in_(hide_ids + keep_ids),
                    Image.visibility == "active",
                )
                .order_by(Image.id)
            )
        )
        .scalars()
        .all()
    )
    wanted_hidden, wanted_kept = set(hide_ids), set(keep_ids)
    to_hide = [img for img in images if img.id in wanted_hidden]
    # A pending page has no content to remember a decision about.
    to_keep = [img for img in images if img.id in wanted_kept and img.blob_sha256 is not None]

    if to_keep:
        now = datetime.now(UTC)
        rows = [
            {"image_id": img.id, "blob_sha256": img.blob_sha256, "user_id": auth["user_id"], "decided_at": now}
            for img in to_keep
        ]
        await db.execute(_upsert(db, ImageKeep, rows, ("blob_sha256", "user_id", "decided_at")))
    hidden_ids = [img.id for img in to_hide]
    kept_ids = [img.id for img in to_keep]
    if to_hide:
        remaining = await hide_image_rows(db, gallery, to_hide)
    else:
        remaining = await active_image_count(db, gallery.id)
    await db.commit()
    return {"hidden_ids": hidden_ids, "kept_ids": kept_ids, "remaining_pages": remaining}


async def hide_suggested(
    db: AsyncSession,
    auth: dict,
    gallery_id: int,
    *,
    min_score: float,
    suggested_before: datetime,
    except_ids: list[int],
) -> dict:
    """Hide every open suggestion of one gallery without review ("hide all").

    ``suggested_before`` limits it to what the user was shown. The rows are
    marked, so providers do not learn from them and a later restore counts as
    a decision to keep (``keep_restored_bulk_images``).
    """
    gallery = await load_editable_gallery(db, gallery_id, auth)
    stmt = _proposed(select(Image), auth, min_score).where(
        Image.gallery_id == gallery.id, HideSuggestion.updated_at <= suggested_before
    )
    if except_ids:
        stmt = stmt.where(Image.id.not_in(except_ids))
    images = list((await db.scalars(stmt.order_by(Image.id))).all())
    hidden_ids = [img.id for img in images]
    if images:
        await hide_image_rows(db, gallery, images)
        await db.execute(
            update(HideSuggestion)
            .where(HideSuggestion.image_id.in_(hidden_ids))
            .values(hidden_in_bulk=True)
            .execution_options(synchronize_session=False)
        )
    await db.commit()
    return {"hidden_ids": hidden_ids}


async def _clear_bulk_marks(db: AsyncSession, image_ids: list[int]) -> list[int]:
    return list(
        (
            await db.scalars(
                update(HideSuggestion)
                .where(HideSuggestion.image_id.in_(image_ids), HideSuggestion.hidden_in_bulk)
                .values(hidden_in_bulk=False)
                .returning(HideSuggestion.image_id)
                .execution_options(synchronize_session=False)
            )
        ).all()
    )


async def keep_restored_bulk_images(db: AsyncSession, auth: dict, images: list[Image]) -> None:
    """The user restored single images of a "hide all": do not propose them again. Does not commit."""
    shas = {img.id: img.blob_sha256 for img in images if img.blob_sha256 is not None}
    if not shas:
        return
    marked = await _clear_bulk_marks(db, list(shas))
    if marked:
        now = datetime.now(UTC)
        rows = [
            {"image_id": i, "blob_sha256": shas[i], "user_id": auth["user_id"], "decided_at": now}
            for i in sorted(marked)
        ]
        await db.execute(_upsert(db, ImageKeep, rows, ("blob_sha256", "user_id", "decided_at")))


async def undo(db: AsyncSession, auth: dict, gallery_id: int, restore_ids: list[int], unkeep_ids: list[int]) -> dict:
    """Restore hidden images and forget keeps, in one transaction."""
    gallery = await load_editable_gallery(db, gallery_id, auth)
    unkept = 0
    if unkeep_ids:
        unkept = len(
            (
                await db.execute(
                    delete(ImageKeep)
                    .where(
                        ImageKeep.image_id.in_(
                            select(Image.id).where(Image.gallery_id == gallery.id, Image.id.in_(unkeep_ids))
                        )
                    )
                    .returning(ImageKeep.image_id)
                    .execution_options(synchronize_session=False)
                )
            ).all()
        )
    images = (
        (
            await db.execute(
                select(Image).where(
                    Image.gallery_id == gallery.id, Image.id.in_(restore_ids), Image.visibility == _HIDDEN
                )
            )
        )
        .scalars()
        .all()
    )
    remaining = await restore_image_rows(db, gallery, list(images))
    if images:
        await _clear_bulk_marks(db, [img.id for img in images])
    await db.commit()
    return {"restored": len(images), "unkept": unkept, "remaining_pages": remaining}


# ── Clean-up page: hidden images ──────────────────────────────────────
#
# Only images a purge would actually delete are counted (hidden, stored in CAS,
# not a linked file, hidden before ``as_of``), so the preview equals the result.


def _purgeable(image, as_of: datetime):
    return and_(
        image.visibility == _HIDDEN,
        image.external_path.is_(None),
        or_(image.hidden_at.is_(None), image.hidden_at < as_of),
    )


def _purgeable_by_sha(auth: dict, as_of: datetime):
    """One row per (gallery, blob) with the number of purgeable images."""
    return (
        select(
            Image.gallery_id.label("gallery_id"),
            Image.blob_sha256.label("sha"),
            Blob.file_size.label("size"),
            func.count().label("n"),
        )
        .join(Gallery, Gallery.id == Image.gallery_id)
        .join(Blob, Blob.sha256 == Image.blob_sha256)
        .where(_purgeable(Image, as_of), Blob.storage == "cas", gallery_write_filter(auth))
        .group_by(Image.gallery_id, Image.blob_sha256, Blob.file_size)
    )


async def _hidden_totals(db: AsyncSession, auth: dict, as_of: datetime) -> tuple[int, int]:
    """(images, bytes) that purging every gallery would delete and free."""
    per_gallery = _purgeable_by_sha(auth, as_of).cte("purgeable")
    by_sha = (
        select(per_gallery.c.sha, per_gallery.c.size, func.sum(per_gallery.c.n).label("n"))
        .group_by(per_gallery.c.sha, per_gallery.c.size)
        .subquery()
    )
    # A blob is freed when the purgeable rows are all the rows that use it.
    refs = (
        select(Image.blob_sha256.label("sha"), func.count().label("refs"))
        .where(Image.blob_sha256.in_(select(per_gallery.c.sha)))
        .group_by(Image.blob_sha256)
        .subquery()
    )
    row = (
        await db.execute(
            select(
                func.coalesce(func.sum(by_sha.c.n), 0),
                func.coalesce(func.sum(case((refs.c.refs <= by_sha.c.n, by_sha.c.size), else_=0)), 0),
            )
            .select_from(by_sha)
            .join(refs, refs.c.sha == by_sha.c.sha)
        )
    ).one()
    return int(row[0]), int(row[1])


async def hidden_galleries(db: AsyncSession, auth: dict, *, offset: int, limit: int) -> dict:
    """Galleries with purgeable images; bytes are what purging that gallery alone frees."""
    as_of = datetime.now(UTC)
    per_sha = _purgeable_by_sha(auth, as_of).subquery()
    other = aliased(Image)
    still_used = exists(
        select(other.id).where(
            other.blob_sha256 == per_sha.c.sha,
            or_(other.gallery_id != per_sha.c.gallery_id, ~_purgeable(other, as_of)),
        )
    )
    grouped = (
        select(
            per_sha.c.gallery_id,
            func.sum(per_sha.c.n).label("n"),
            func.sum(case((still_used, 0), else_=per_sha.c.size)).label("bytes"),
        )
        .group_by(per_sha.c.gallery_id)
        .subquery()
    )
    rows = (
        await db.execute(
            select(
                Gallery.id,
                Gallery.source,
                Gallery.source_id,
                Gallery.title,
                grouped.c.n,
                grouped.c.bytes,
                func.count().over().label("total"),
            )
            .join(grouped, grouped.c.gallery_id == Gallery.id)
            .order_by(grouped.c.bytes.desc(), Gallery.id)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    if rows:
        total = rows[0].total
    else:  # an offset past the end still reports the total
        total = (await db.execute(select(func.count()).select_from(grouped))).scalar_one()
    return {
        "total": total,
        "as_of": as_of.isoformat(),
        "items": [
            {
                "gallery_id": row.id,
                "source": row.source,
                "source_id": row.source_id,
                "title": row.title,
                "count": int(row.n),
                "reclaimable_bytes": int(row.bytes),
            }
            for row in rows
        ],
    }
