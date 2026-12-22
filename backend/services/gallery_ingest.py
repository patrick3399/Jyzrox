"""Primitives shared by the ingest paths: batch import, folder import and progressive import.

None of them commits; callers own the transaction and the lock order (blobs
before galleries, BE-T24).
"""

import uuid
from collections import Counter

from sqlalchemy import case, func, literal, literal_column, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.sql import select

from db.models import DownloadJob, ExcludedBlob, Gallery, GalleryMetadataFieldState, Image
from services.cas import increment_ref_count


def subscription_artist_id(source: str, source_id: str, artist_id: str | None, source_url: str | None) -> str | None:
    if artist_id:
        return artist_id
    # Only an account URL makes the gallery its own artist (ADR 0016); any
    # other gallery without metadata artist has none, not its own id.
    if source_url and source and source_id:
        from plugins.builtin.gallery_dl._identity import is_account_url

        if is_account_url(source_url):
            return f"{source}:{source_id}"
    return None


def _title_locked_expr():
    """Correlated EXISTS: the gallery's title is manually locked.

    Explicit ``correlate(Gallery)`` keeps ``galleries`` out of the subquery
    FROM when used inside INSERT ... ON CONFLICT.
    """
    # literal_column keeps ``galleries`` out of the subquery FROM even when the
    # expression is compiled outside an enclosing statement.
    return (
        select(literal(1))
        .where(
            GalleryMetadataFieldState.gallery_id == literal_column("galleries.id"),
            GalleryMetadataFieldState.field_name == "title",
            GalleryMetadataFieldState.locked.is_(True),
        )
        .correlate(Gallery)
        .exists()
    )


def lock_aware_title_set(excluded):
    """ON CONFLICT value for ``title``: keep a locked title, else blank-safe replace."""
    return case(
        (_title_locked_expr(), Gallery.title),
        else_=func.coalesce(func.nullif(excluded.title, ""), Gallery.title),
    )


def metadata_conflict_set(
    excluded,
    *,
    include_title_tags: bool,
    download_status: str = "downloading",
    first_source_url_wins: bool = True,
) -> dict:
    """ON CONFLICT SET mapping for a gallery upsert (BR-007).

    A re-download attaching to an existing gallery must not clobber non-empty
    metadata with blank values: empty/NULL title and empty tag arrays keep the
    existing row and artist_id only overwrites when the new value is non-NULL.
    A manually locked title (``gallery_metadata_field_states.locked``) is
    never overwritten. ``include_title_tags=False`` is for the URL-fallback
    path, whose title is derived from the URL path and must never overwrite
    real metadata.

    A NULL source_url never clears the stored one. ``first_source_url_wins``
    keeps the URL the gallery was originally created from; batch import passes
    False, where a new URL replaces it.
    """
    urls = (Gallery.source_url, excluded.source_url)
    set_: dict = {
        "download_status": download_status,
        "artist_id": func.coalesce(excluded.artist_id, Gallery.artist_id),
        "source_url": func.coalesce(*(urls if first_source_url_wins else reversed(urls))),
        "source_pages": func.coalesce(excluded.source_pages, Gallery.source_pages),
    }
    if include_title_tags:
        set_["title"] = lock_aware_title_set(excluded)
        # cardinality(NULL) is NULL → condition falsy → existing tags kept.
        set_["tags_array"] = case(
            (func.cardinality(excluded.tags_array) > 0, excluded.tags_array),
            else_=Gallery.tags_array,
        )
    return set_


async def record_locked_title_source(session, gallery_id: int, title: str | None) -> None:
    """Refresh the pending source value of a locked title after a re-download.

    A locked title is not overwritten by the upsert; the incoming source title
    is stored in ``source_value`` so the workbench can show the pending diff.
    Core statement on the field-state table only (no gallery ORM mutation).
    """
    if not title or not title.strip():
        return
    await session.execute(
        update(GalleryMetadataFieldState)
        .where(
            GalleryMetadataFieldState.gallery_id == gallery_id,
            GalleryMetadataFieldState.field_name == "title",
            GalleryMetadataFieldState.locked.is_(True),
        )
        .values(source_value=title, updated_at=func.now())
    )


async def attach_job_to_gallery(session, db_job_id: str | None, gallery_id: int) -> None:
    """Point the DownloadJob, if there is one, at the gallery it fills."""
    if not db_job_id:
        return
    job = await session.get(DownloadJob, uuid.UUID(db_job_id))
    if job:
        job.gallery_id = gallery_id


async def excluded_hashes(session, gallery_id: int) -> set[str]:
    """Blob hashes the user purged from this gallery."""
    rows = await session.execute(select(ExcludedBlob.blob_sha256).where(ExcludedBlob.gallery_id == gallery_id))
    return set(rows.scalars().all())


async def insert_images(session, values: list[dict]) -> list:
    """Insert Image rows, skipping conflicts, and count a blob ref for each inserted one.

    Returns the inserted ``(id, blob_sha256)`` rows. The blobs must already be
    flushed.
    """
    if not values:
        return []
    stmt = pg_insert(Image).values(values).on_conflict_do_nothing().returning(Image.id, Image.blob_sha256)
    inserted = (await session.execute(stmt)).all()
    for sha256, count in Counter(row.blob_sha256 for row in inserted).items():
        await increment_ref_count(sha256, session, count)
    return inserted


async def count_pages(session, gallery_id: int) -> int:
    """``galleries.pages``: the active images, not hidden, replaced or excluded ones."""
    return (
        await session.execute(
            select(func.count(Image.id)).where(Image.gallery_id == gallery_id, Image.visibility == "active")
        )
    ).scalar_one()


def terminal_status(*, failed: int, succeeded: int, partial: bool = False) -> str:
    """Download status of a finished ingest run from its per-file outcomes (HR-002).

    ``partial`` is a caller's verdict that the run is incomplete anyway; a run
    where every file failed is ``failed`` regardless.
    """
    if failed and not succeeded:
        return "failed"
    if failed or partial:
        return "partial"
    return "complete"
