"""Batch restore places images like sequential single restores, in one pass."""

import random

import pytest
from sqlalchemy import event, select, text

from db.models import Gallery, Image
from services.library_image_visibility import restore_image_row, restore_image_rows


async def _seed(db, gallery_id: int, rows: list[tuple[int, int, int | None, bool]]) -> None:
    """rows: (offset, page, source_position, hidden)."""
    await db.execute(
        text("INSERT INTO galleries (id, source, source_id, pages) VALUES (:i, 'local', :s, 0)"),
        {"i": gallery_id, "s": str(gallery_id)},
    )
    for offset, page, position, hidden in rows:
        image_id = gallery_id * 1000 + offset
        await db.execute(
            text(
                "INSERT INTO images (id, gallery_id, page_num, external_path, visibility, source_position) "
                "VALUES (:i, :g, :p, :e, :v, :sp)"
            ),
            {
                "i": image_id,
                "g": gallery_id,
                "p": -image_id if hidden else page,
                "e": f"/x/{image_id}",
                "v": "user_hidden" if hidden else "active",
                "sp": position,
            },
        )
    await db.commit()


async def _load(db, gallery_id: int, visibility: str) -> list[Image]:
    stmt = select(Image).where(Image.gallery_id == gallery_id, Image.visibility == visibility)
    return list((await db.execute(stmt)).scalars().all())


async def _order(db, gallery_id: int) -> list[tuple[int, int]]:
    stmt = text(
        "SELECT id % 1000, page_num FROM images WHERE gallery_id = :g AND visibility = 'active' ORDER BY page_num"
    )
    return [tuple(row) for row in (await db.execute(stmt, {"g": gallery_id})).all()]


def _random_rows(rng: random.Random) -> list[tuple[int, int, int | None, bool]]:
    total = rng.randint(1, 25)
    hidden = set(rng.sample(range(total), rng.randint(1, total)))
    none_share = rng.choice((0.0, 0.3, 0.7, 1.0))
    # Gapless, as hiding leaves them: single restores assume it.
    pages = iter(rng.sample(range(1, total - len(hidden) + 1), total - len(hidden)))
    rows = []
    for offset in range(total):
        position = None if rng.random() < none_share else rng.randint(1, total + 3)
        rows.append((offset, 0 if offset in hidden else next(pages), position, offset in hidden))
    return rows


@pytest.mark.parametrize("seed", range(150))
async def test_batch_restore_matches_sequential_single_restores(db_session, seed):
    rows = _random_rows(random.Random(seed))  # noqa: S311
    for gallery_id in (1, 2):
        await _seed(db_session, gallery_id, rows)

    single = await db_session.get(Gallery, 1)
    hidden = await _load(db_session, 1, "user_hidden")
    for img in sorted(hidden, key=lambda i: (i.source_position is None, i.source_position or 0, i.id)):
        await restore_image_row(db_session, single, img)
    await db_session.commit()

    batch = await db_session.get(Gallery, 2)
    remaining = await restore_image_rows(db_session, batch, await _load(db_session, 2, "user_hidden"))
    await db_session.commit()

    assert await _order(db_session, 2) == await _order(db_session, 1)
    assert remaining == batch.pages == len(rows)


async def test_batch_restore_compacts_gaps(db_session):
    await _seed(db_session, 1, [(1, 4, None, False), (2, 9, None, False), (3, 0, 2, True), (4, 0, None, True)])
    gallery = await db_session.get(Gallery, 1)
    assert await restore_image_rows(db_session, gallery, await _load(db_session, 1, "user_hidden")) == 4
    await db_session.commit()
    assert await _order(db_session, 1) == [(1, 1), (3, 2), (2, 3), (4, 4)]


async def test_batch_restore_statement_count_does_not_grow_with_images(db_session, db_engine):
    counts = []
    for gallery_id, hidden in ((1, 2), (2, 40)):
        rows = [(n, n + 1, None, False) for n in range(10)]
        rows += [(10 + n, 0, n + 1, True) for n in range(hidden)]
        await _seed(db_session, gallery_id, rows)
        gallery = await db_session.get(Gallery, gallery_id)
        images = await _load(db_session, gallery_id, "user_hidden")

        statements: list[str] = []
        flushes: list[int] = []

        def record(conn, cursor, statement, parameters, context, executemany, log=statements):
            log.append(statement.split()[0])

        def flushed(session, context, log=flushes):
            log.append(1)

        event.listen(db_engine.sync_engine, "before_cursor_execute", record)
        event.listen(db_session.sync_session, "after_flush", flushed)
        await restore_image_rows(db_session, gallery, images)
        event.remove(db_engine.sync_engine, "before_cursor_execute", record)
        event.remove(db_session.sync_session, "after_flush", flushed)
        await db_session.commit()
        counts.append((statements.count("SELECT"), len(flushes)))

    assert counts == [(1, 2), (1, 2)]
