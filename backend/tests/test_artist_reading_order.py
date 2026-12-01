"""Reading order of GET /api/library/artists/{artist_id}/images (continuous reading)."""

from sqlalchemy import text

ARTIST = "pixiv:reading_order"
URL = f"/api/library/artists/{ARTIST}/images"


async def _gallery(
    db_session,
    name,
    *,
    title=None,
    posted_at=None,
    added_at="2025-01-01 00:00:00",
    pages=1,
    visibility="public",
    owner=None,
    deleted_at=None,
):
    """Insert one gallery of this artist plus ``pages`` active images named ``<name>-<page>``."""
    await db_session.execute(
        text(
            "INSERT INTO galleries (source, source_id, title, download_status, tags_array, artist_id, "
            "posted_at, added_at, visibility, created_by_user_id, deleted_at) "
            "VALUES ('pixiv', :sid, :title, 'completed', '[]', :aid, :posted, :added, :vis, :owner, :deleted)"
        ),
        {
            "sid": f"ro-{name}",
            "title": title,
            "aid": ARTIST,
            "posted": posted_at,
            "added": added_at,
            "vis": visibility,
            "owner": owner,
            "deleted": deleted_at,
        },
    )
    gallery_id = (await db_session.execute(text("SELECT last_insert_rowid()"))).scalar()
    for page_num in range(1, pages + 1):
        await _image(db_session, gallery_id, name, page_num)
    await db_session.commit()
    return gallery_id


async def _image(db_session, gallery_id, name, page_num, visibility="active"):
    await db_session.execute(
        text(
            "INSERT INTO images (gallery_id, page_num, filename, visibility) VALUES (:gid, :page_num, :fn, :visibility)"
        ),
        {"gid": gallery_id, "page_num": page_num, "fn": f"{name}-{page_num}", "visibility": visibility},
    )
    await db_session.commit()


async def _get(client, **params):
    response = await client.get(URL, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def _names(client, **params):
    return [image["filename"] for image in (await _get(client, **params))["images"]]


async def _walk(client, limit, **params):
    """Follow has_next to the end, returning every filename in page order."""
    names = []
    for page in range(50):
        data = await _get(client, page=page, limit=limit, **params)
        names += [image["filename"] for image in data["images"]]
        if not data["has_next"]:
            return names
    raise AssertionError("has_next never became false")


# ---------------------------------------------------------------------------
# posted_at / added_at
# ---------------------------------------------------------------------------


async def _backfilled_artist(db_session):
    # A backfill imports newest-to-oldest; a later incremental run then adds p4.
    await _gallery(db_session, "p3", posted_at="2024-03-01 00:00:00", added_at="2025-01-01 00:00:01")
    await _gallery(db_session, "p2", posted_at="2024-02-01 00:00:00", added_at="2025-01-01 00:00:02")
    await _gallery(db_session, "p1", posted_at="2024-01-01 00:00:00", added_at="2025-01-01 00:00:03")
    await _gallery(db_session, "p4", posted_at="2024-04-01 00:00:00", added_at="2025-02-01 00:00:00")


async def test_artist_images_backfill_imported_newest_first_reads_latest_published_first_by_default(client, db_session):
    await _backfilled_artist(db_session)

    assert await _names(client) == ["p4-1", "p3-1", "p2-1", "p1-1"]
    assert await _names(client, sort="posted_at", dir="asc") == ["p1-1", "p2-1", "p3-1", "p4-1"]


async def test_artist_images_added_at_sort_follows_import_time_in_both_dirs(client, db_session):
    await _backfilled_artist(db_session)

    assert await _names(client, sort="added_at", dir="asc") == ["p3-1", "p2-1", "p1-1", "p4-1"]
    assert await _names(client, sort="added_at", dir="desc") == ["p4-1", "p1-1", "p2-1", "p3-1"]


async def test_artist_images_null_posted_at_is_last_in_both_dirs(client, db_session):
    # Undated galleries have the earliest ids so NULL placement cannot pass by accident.
    await _gallery(db_session, "undated-late", added_at="2025-01-02 00:00:00")
    await _gallery(db_session, "undated-early", added_at="2025-01-01 00:00:00")
    await _gallery(db_session, "old", posted_at="2024-01-01 00:00:00", added_at="2025-01-03 00:00:00")
    await _gallery(db_session, "new", posted_at="2024-02-01 00:00:00", added_at="2025-01-04 00:00:00")

    # Undated galleries tie on NULL, so the gallery id decides, not added_at.
    assert await _names(client, sort="posted_at", dir="asc") == [
        "old-1",
        "new-1",
        "undated-late-1",
        "undated-early-1",
    ]
    assert await _names(client, sort="posted_at", dir="desc") == [
        "new-1",
        "old-1",
        "undated-early-1",
        "undated-late-1",
    ]


async def test_artist_images_equal_posted_at_is_broken_by_gallery_id_in_requested_dir(client, db_session):
    await _gallery(db_session, "second", posted_at="2024-01-01 00:00:00", added_at="2025-01-02 00:00:00")
    await _gallery(db_session, "first", posted_at="2024-01-01 00:00:00", added_at="2025-01-01 00:00:00")

    assert await _names(client, sort="posted_at", dir="asc") == ["second-1", "first-1"]
    assert await _names(client, sort="posted_at", dir="desc") == ["first-1", "second-1"]


async def test_artist_images_equal_timestamps_do_not_interleave_galleries_across_pagination(client, db_session):
    same = {"title": "same", "posted_at": "2024-01-01 00:00:00", "added_at": "2025-01-01 00:00:00", "pages": 0}
    first = await _gallery(db_session, "a", **same)
    second = await _gallery(db_session, "b", **same)
    # Pages arrive alternating, so image ids alone would interleave the galleries.
    for page_num in (1, 2, 3):
        await _image(db_session, first, "a", page_num)
        await _image(db_session, second, "b", page_num)

    ascending = ["a-1", "a-2", "a-3", "b-1", "b-2", "b-3"]
    descending = ["b-1", "b-2", "b-3", "a-1", "a-2", "a-3"]
    for sort in ("posted_at", "added_at", "title"):
        assert await _walk(client, 2, sort=sort, dir="asc") == ascending, sort
        assert await _walk(client, 2, sort=sort, dir="desc") == descending, sort


async def test_artist_images_desc_keeps_pages_inside_a_gallery_ascending(client, db_session):
    first = await _gallery(
        db_session,
        "a",
        title="vol 1",
        posted_at="2024-01-01 00:00:00",
        added_at="2025-01-01 00:00:00",
        pages=0,
    )
    await _gallery(
        db_session, "b", title="vol 2", posted_at="2024-02-01 00:00:00", added_at="2025-01-02 00:00:00", pages=2
    )
    # Inserted out of order so that insertion order cannot satisfy the assertion.
    for page_num in (3, 1, 2):
        await _image(db_session, first, "a", page_num)

    for sort in ("posted_at", "added_at", "title"):
        assert await _names(client, sort=sort, dir="desc") == ["b-1", "b-2", "a-1", "a-2", "a-3"], sort


async def test_artist_images_duplicate_page_num_is_broken_by_image_id_in_desc(client, db_session):
    gallery_id = await _gallery(db_session, "dup", pages=0)
    await _image(db_session, gallery_id, "x", 1)
    await _image(db_session, gallery_id, "y", 1)

    for sort in ("posted_at", "added_at", "title"):
        assert await _walk(client, 1, sort=sort, dir="desc") == ["x-1", "y-1"], sort


# ---------------------------------------------------------------------------
# title
# ---------------------------------------------------------------------------


def test_natural_title_key_keeps_series_together_with_full_width_digits():
    from services.gallery_sort import natural_title_key

    assert (
        natural_title_key("拘束ラクガキ（薫子）")
        < natural_title_key("拘束ラクガキ（薫子２）")
        < natural_title_key("拘束ラクガキ（薫子１０）")
    )
    assert natural_title_key("（潤５）") < natural_title_key("（潤５.１）")
    assert natural_title_key("VOL 2") == natural_title_key("vol ２")
    assert natural_title_key(None) == ""


async def _titled_artist(db_session):
    # Import and publish order both disagree with the title order.
    titles = [
        ("k10", "拘束ラクガキ（薫子１０）", 2),
        ("j51", "（潤５.１）", 1),
        ("k1", "拘束ラクガキ（薫子）", 3),
        ("untitled", None, 1),
        ("j5", "（潤５）", 2),
        ("blank", "", 1),
        ("k2", "拘束ラクガキ（薫子２）", 1),
    ]
    for index, (name, title, pages) in enumerate(titles):
        await _gallery(
            db_session,
            name,
            title=title,
            pages=pages,
            posted_at=f"2024-01-{index + 1:02d} 00:00:00",
            added_at=f"2025-01-{index + 1:02d} 00:00:00",
        )


# "(" sorts before CJK; the empty titles are last in asc, earlier posted_at ("untitled") first.
_TITLE_ASC = ["j5", "j51", "k1", "k2", "k10", "untitled", "blank"]
_TITLE_PAGES = {"j5": 2, "j51": 1, "k1": 3, "k2": 1, "k10": 2, "untitled": 1, "blank": 1}


def _expand(order):
    return [f"{name}-{page}" for name in order for page in range(1, _TITLE_PAGES[name] + 1)]


async def test_artist_images_title_sort_is_natural_order_in_both_dirs(client, db_session):
    await _titled_artist(db_session)

    assert await _names(client, sort="title", dir="asc") == _expand(_TITLE_ASC)
    assert await _names(client, sort="title", dir="desc") == _expand(_TITLE_ASC[::-1])


async def test_artist_images_title_sort_page_boundaries_inside_galleries_are_stable(client, db_session):
    await _titled_artist(db_session)

    for limit in (1, 2, 4):
        assert await _walk(client, limit, sort="title", dir="asc") == _expand(_TITLE_ASC), limit
        assert await _walk(client, limit, sort="title", dir="desc") == _expand(_TITLE_ASC[::-1]), limit


async def test_artist_images_title_sort_page_past_the_end_is_empty(client, db_session):
    await _titled_artist(db_session)

    data = await _get(client, sort="title", page=9, limit=40)

    assert data["images"] == []
    assert data["total"] == 11
    assert data["has_next"] is False


async def test_artist_images_equal_titles_tie_on_posted_at_with_undated_last(client, db_session):
    await _gallery(db_session, "undated", title="same")
    await _gallery(db_session, "later", title="same", posted_at="2024-02-01 00:00:00")
    await _gallery(db_session, "earlier", title="same", posted_at="2024-01-01 00:00:00")

    assert await _names(client, sort="title", dir="asc") == ["earlier-1", "later-1", "undated-1"]


# ---------------------------------------------------------------------------
# visibility / access / parameters
# ---------------------------------------------------------------------------


async def test_artist_images_hidden_and_replaced_images_are_excluded_from_images_and_total(client, db_session):
    gallery_id = await _gallery(db_session, "g", pages=0)
    await _image(db_session, gallery_id, "g", 1)
    await _image(db_session, gallery_id, "g", 2, visibility="hidden")
    await _image(db_session, gallery_id, "g", 3, visibility="replaced")
    await _image(db_session, gallery_id, "g", 4)

    for sort in ("posted_at", "added_at", "title"):
        data = await _get(client, sort=sort, limit=2)
        assert [image["filename"] for image in data["images"]] == ["g-1", "g-4"], sort
        assert data["total"] == 2, sort
        assert data["has_next"] is False, sort


async def test_artist_images_gallery_with_only_hidden_images_returns_empty_list(client, db_session):
    gallery_id = await _gallery(db_session, "g", pages=0)
    await _image(db_session, gallery_id, "g", 1, visibility="hidden")

    for sort in ("posted_at", "title"):
        data = await _get(client, sort=sort)
        assert data["images"] == [], sort
        assert data["total"] == 0, sort
        assert data["has_next"] is False, sort


async def test_artist_images_private_and_trashed_galleries_stay_excluded_for_member(make_client, db_session):
    await db_session.execute(
        text("INSERT OR IGNORE INTO users (id, username, password_hash, role) VALUES (2, 'other', 'x', 'member')")
    )
    await _gallery(db_session, "public", title="2")
    await _gallery(db_session, "private", title="1", visibility="private", owner=2)
    await _gallery(db_session, "trashed", title="3", deleted_at="2025-01-01 00:00:00")

    async with make_client(user_id=1, role="member") as member:
        for sort in ("posted_at", "added_at", "title"):
            data = await _get(member, sort=sort)
            assert [image["filename"] for image in data["images"]] == ["public-1"], sort
            assert data["total"] == 1, sort


async def test_artist_images_removed_newest_oldest_sort_values_are_rejected(client, db_session):
    await _gallery(db_session, "g")

    for params in ({"sort": "newest"}, {"sort": "oldest"}, {"dir": "sideways"}):
        response = await client.get(URL, params=params)
        assert response.status_code == 422, params
