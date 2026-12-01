"""The artist galleries grid and the artist reader share one gallery order.

GET /api/library/galleries?artist=...&sort=...&dir=... (grid) must list galleries in exactly the
order GET /api/library/artists/{artist_id}/images (reader) reads them.

SQLite has no PostgreSQL array operators: SQLAlchemy emits ``&&`` / ``@>`` literally and SQLite
rejects them. The ``pg_array_ops`` fixture rewrites those two operators on ``galleries.tags_array``
into SQLite functions with the same set semantics, so the real WHERE clauses are executed.
"""

import base64
import hashlib
import hmac
import json
import re

import pytest
from sqlalchemy import event, text

ARTIST = "pixiv:shared_sort"
LIST_URL = "/api/library/galleries"
IMAGES_URL = f"/api/library/artists/{ARTIST}/images"

_ARRAY_OP = re.compile(r"galleries\.tags_array (&&|@>) \?")
_ARRAY_FUNCTIONS = {
    "&&": ("pg_array_overlap", lambda column, value: bool(set(json.loads(column)) & set(json.loads(value)))),
    "@>": ("pg_array_contains", lambda column, value: set(json.loads(value)) <= set(json.loads(column))),
}


@pytest.fixture
def pg_array_ops(db_engine):
    """Emulate ``galleries.tags_array && ?`` and ``@> ?``; yields the operators that were executed."""
    used: list[str] = []

    def _rewrite(conn, cursor, statement, parameters, context, executemany):
        def _replace(match):
            name, function = _ARRAY_FUNCTIONS[match.group(1)]
            conn.connection.dbapi_connection.create_function(name, 2, function)
            used.append(match.group(1))
            return f"{name}(galleries.tags_array, ?)"

        return _ARRAY_OP.sub(_replace, statement), parameters

    event.listen(db_engine.sync_engine, "before_cursor_execute", _rewrite, retval=True)
    yield used
    event.remove(db_engine.sync_engine, "before_cursor_execute", _rewrite)


async def _gallery(
    db_session,
    name,
    *,
    title=None,
    posted_at=None,
    added_at="2025-01-01 00:00:00.000000",
    pages=1,
    artist=ARTIST,
    tags=(),
    category=None,
    source="pixiv",
):
    """Insert one gallery plus ``pages`` active images. Timestamps use the ORM's SQLite shape."""
    await db_session.execute(
        text(
            "INSERT INTO galleries (source, source_id, title, download_status, tags_array, artist_id, "
            "posted_at, added_at, category, pages, visibility) "
            "VALUES (:source, :sid, :title, 'completed', :tags, :aid, :posted, :added, :category, :pages, 'public')"
        ),
        {
            "source": source,
            "sid": f"ss-{name}",
            "title": title,
            "tags": json.dumps(list(tags)),
            "aid": artist,
            "posted": posted_at,
            "added": added_at,
            "category": category,
            "pages": pages,
        },
    )
    gallery_id = (await db_session.execute(text("SELECT last_insert_rowid()"))).scalar()
    for page_num in range(1, pages + 1):
        await db_session.execute(
            text(
                "INSERT INTO images (gallery_id, page_num, filename, visibility) "
                "VALUES (:gid, :page_num, :fn, 'active')"
            ),
            {"gid": gallery_id, "page_num": page_num, "fn": f"{name}-{page_num}"},
        )
    await db_session.commit()
    return gallery_id


def _ts(day: str) -> str:
    return f"{day} 00:00:00.000000"


# name: (title, posted day, added day, pages). Insertion order is id order.
_DATA = {
    "k10": ("vol 10", "2024-03-01", "2025-01-01", 2),
    "k2": ("vol 2", "2024-01-01", "2025-01-05", 1),
    "wide3": ("vol ３", None, "2025-01-03", 3),
    "same-a": ("same", "2024-02-01", "2025-01-04", 1),
    # Same title and posted_at as same-a, imported earlier: only the id may break the posted_at tie.
    "same-b": ("same", "2024-02-01", "2025-01-02", 2),
    "same-undated": ("same", None, "2025-01-04", 1),
    "untitled": (None, "2024-04-01", "2025-01-06", 2),
}

_TITLE_ASC = ["same-a", "same-b", "same-undated", "k2", "wide3", "k10", "untitled"]
_EXPECTED = {
    ("posted_at", "asc"): ["k2", "same-a", "same-b", "k10", "untitled", "wide3", "same-undated"],
    ("posted_at", "desc"): ["untitled", "k10", "same-b", "same-a", "k2", "same-undated", "wide3"],
    ("added_at", "asc"): ["k10", "same-b", "wide3", "same-a", "same-undated", "k2", "untitled"],
    ("added_at", "desc"): ["untitled", "k2", "same-undated", "same-a", "wide3", "same-b", "k10"],
    ("title", "asc"): _TITLE_ASC,
    ("title", "desc"): _TITLE_ASC[::-1],
}


async def _seed(db_session, tags: dict[str, list[str]] | None = None) -> dict[str, int]:
    ids = {}
    for name, (title, posted, added, pages) in _DATA.items():
        ids[name] = await _gallery(
            db_session,
            name,
            title=title,
            posted_at=_ts(posted) if posted else None,
            added_at=_ts(added),
            pages=pages,
            tags=(tags or {}).get(name, ()),
        )
    # A different artist's gallery must never appear in either walk.
    await _gallery(db_session, "foreign", title="same", posted_at=_ts("2024-02-01"), artist="pixiv:someone_else")
    return ids


async def _list(client, **params) -> dict:
    response = await client.get(LIST_URL, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def _walk_list(client, limit=2, **params) -> tuple[list[int], list[int]]:
    """Page-mode walk, as the PWA does it. Returns (gallery ids, total reported by each page)."""
    ids: list[int] = []
    totals: list[int] = []
    for page in range(50):
        data = await _list(client, artist=ARTIST, page=page, limit=limit, **params)
        assert "next_cursor" not in data
        totals.append(data["total"])
        ids += [g["id"] for g in data["galleries"]]
        if len(ids) >= data["total"]:
            return ids, totals
        assert data["galleries"], "empty page before total was reached"
    raise AssertionError("walk did not terminate")


async def _walk_images(client, limit=3, **params) -> tuple[list[int], int]:
    """Follow has_next. Returns (gallery id of every image in reading order, total)."""
    gallery_ids: list[int] = []
    for page in range(50):
        response = await client.get(IMAGES_URL, params={"page": page, "limit": limit, **params})
        assert response.status_code == 200, response.text
        data = response.json()
        gallery_ids += [image["gallery_id"] for image in data["images"]]
        if not data["has_next"]:
            return gallery_ids, data["total"]
    raise AssertionError("has_next never became false")


def _runs(gallery_ids: list[int]) -> list[int]:
    """Collapse consecutive repeats; an interleaved gallery would stay listed twice."""
    return [gid for index, gid in enumerate(gallery_ids) if index == 0 or gallery_ids[index - 1] != gid]


# ---------------------------------------------------------------------------
# parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("sort", "direction"), list(_EXPECTED))
async def test_artist_grid_and_reader_walk_galleries_in_identical_order(client, db_session, sort, direction):
    ids = await _seed(db_session)
    expected = [ids[name] for name in _EXPECTED[(sort, direction)]]

    listed, _ = await _walk_list(client, sort=sort, dir=direction)
    read, total_images = await _walk_images(client, sort=sort, dir=direction)

    assert listed == expected
    assert _runs(read) == expected
    assert total_images == len(read) == sum(row[3] for row in _DATA.values())


@pytest.mark.parametrize("sort", ["posted_at", "added_at", "title"])
async def test_artist_images_without_dir_reads_in_descending_order_like_the_list(client, db_session, sort):
    ids = await _seed(db_session)
    expected = [ids[name] for name in _EXPECTED[(sort, "desc")]]

    listed, _ = await _walk_list(client, sort=sort)
    read, _ = await _walk_images(client, sort=sort)

    assert listed == expected
    assert _runs(read) == expected


# ---------------------------------------------------------------------------
# blocked tags
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sort", ["posted_at", "added_at", "title"])
async def test_artist_images_blocked_tag_hides_same_galleries_as_the_list(client, db_session, pg_array_ops, sort):
    ids = await _seed(
        db_session,
        tags={"k2": ["general:blocked"], "same-b": ["general:ok", "artist:nope"], "k10": ["general:ok"]},
    )
    await db_session.execute(
        text(
            "INSERT INTO blocked_tags (user_id, namespace, name) VALUES "
            "(1, 'general', 'blocked'), (1, 'artist', 'nope'), (2, 'general', 'ok')"
        )
    )
    await db_session.commit()
    expected = [ids[name] for name in _EXPECTED[(sort, "desc")] if name not in ("k2", "same-b")]

    listed, totals = await _walk_list(client, sort=sort)
    assert listed == expected
    assert set(totals) == {len(expected)}

    pg_array_ops.clear()
    read, total_images = await _walk_images(client, limit=2, sort=sort)
    assert _runs(read) == expected
    # k2 has 1 page and same-b has 2: neither may be counted.
    assert total_images == len(read) == sum(row[3] for row in _DATA.values()) - 3
    assert "&&" in pg_array_ops


async def test_artist_images_all_galleries_blocked_returns_empty_not_404(client, db_session, pg_array_ops):
    await _gallery(db_session, "only", tags=["general:blocked"])
    await db_session.execute(
        text("INSERT INTO blocked_tags (user_id, namespace, name) VALUES (1, 'general', 'blocked')")
    )
    await db_session.commit()

    for sort in ("posted_at", "title"):
        response = await client.get(IMAGES_URL, params={"sort": sort})
        assert response.status_code == 200, response.text
        data = response.json()
        assert (data["images"], data["total"], data["has_next"]) == ([], 0, False), sort
        listed = await _list(client, artist=ARTIST, sort=sort)
        assert (listed["galleries"], listed["total"]) == ([], 0), sort


# ---------------------------------------------------------------------------
# natural title page mode on the list
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("limit", [1, 2, 3, 100])
async def test_artist_title_list_paging_keeps_natural_order_and_total_on_every_page(client, db_session, limit):
    ids = await _seed(db_session)

    for direction in ("asc", "desc"):
        listed, totals = await _walk_list(client, limit=limit, sort="title", dir=direction)
        assert listed == [ids[name] for name in _EXPECTED[("title", direction)]], direction
        assert set(totals) == {len(_DATA)}, direction


async def test_artist_title_list_page_past_the_end_is_empty_with_total(client, db_session):
    await _seed(db_session)

    data = await _list(client, artist=ARTIST, sort="title", page=40, limit=20)

    assert data == {"total": len(_DATA), "page": 40, "galleries": []}


async def test_artist_title_list_applies_every_filter_and_total_reflects_them(client, db_session, pg_array_ops):
    keep = {"tags": ["general:keep"], "category": "manga"}
    two = await _gallery(db_session, "m2", title="match 2", **keep)
    ten = await _gallery(db_session, "m10", title="match 10", **keep)
    one = await _gallery(db_session, "m1", title="match 1", **keep)
    await _gallery(db_session, "other-title", title="zzz 1", **keep)
    await _gallery(db_session, "other-category", title="match 3", tags=["general:keep"], category="cg")
    await _gallery(db_session, "missing-tag", title="match 4", category="manga")
    await _gallery(db_session, "excluded", title="match 5", category="manga", tags=["general:keep", "general:no"])
    await _gallery(db_session, "other-source", title="match 6", source="twitter", **keep)
    not_favorite = await _gallery(db_session, "m7", title="match 7", **keep)
    await _gallery(db_session, "other-artist", title="match 8", artist="pixiv:someone_else", **keep)
    for gallery_id in (two, ten, one):
        await db_session.execute(
            text("INSERT INTO user_favorites (user_id, gallery_id) VALUES (1, :gid)"), {"gid": gallery_id}
        )
    await db_session.commit()
    filters = {
        "artist": ARTIST,
        "sort": "title",
        "dir": "asc",
        "q": "match",
        "category": "manga",
        "source": "pixiv",
        "tags": "general:keep",
        "exclude_tags": "general:no",
    }

    first = await _list(client, favorited="true", limit=2, page=0, **filters)
    second = await _list(client, favorited="true", limit=2, page=1, **filters)
    unfavorited_too = await _list(client, limit=100, **filters)

    assert [g["id"] for g in first["galleries"]] == [one, two]
    assert [g["id"] for g in second["galleries"]] == [ten]
    assert first["total"] == second["total"] == 3
    assert [g["id"] for g in unfavorited_too["galleries"]] == [one, two, not_favorite, ten]
    assert unfavorited_too["total"] == 4
    assert [g["is_favorited"] for g in first["galleries"]] == [True, True]


async def test_artist_title_list_excludes_inaccessible_galleries_for_member(make_client, db_session):
    await db_session.execute(
        text("INSERT OR IGNORE INTO users (id, username, password_hash, role) VALUES (2, 'other', 'x', 'member')")
    )
    public = await _gallery(db_session, "public", title="2")
    private = await _gallery(db_session, "private", title="1")
    await db_session.execute(
        text("UPDATE galleries SET visibility = 'private', created_by_user_id = 2 WHERE id = :gid"), {"gid": private}
    )
    await db_session.commit()

    async with make_client(user_id=1, role="member") as member:
        data = await _list(member, artist=ARTIST, sort="title")

    assert [g["id"] for g in data["galleries"]] == [public]
    assert data["total"] == 1


@pytest.mark.parametrize("sort", ["posted_at", "title"])
async def test_artist_list_page_beyond_500_is_rejected_for_new_sorts(client, db_session, sort):
    await _seed(db_session)

    response = await client.get(LIST_URL, params={"artist": ARTIST, "sort": sort, "page": 501})

    assert response.status_code == 400
    assert "Page depth" in response.json()["detail"]


# ---------------------------------------------------------------------------
# title without artist, default behaviour
# ---------------------------------------------------------------------------


async def test_list_title_sort_without_artist_uses_database_collation_with_untitled_last(client, db_session):
    ids = await _seed(db_session)

    data = await _list(client, sort="title", dir="asc", limit=100)

    names = {gallery_id: name for name, gallery_id in ids.items()}
    # Binary collation on SQLite: "vol 10" < "vol 2" (not natural order); NULL titles last.
    assert [names[g["id"]] for g in data["galleries"] if g["id"] in names] == [
        "same-a",
        "same-b",
        "same-undated",
        "k10",
        "k2",
        "wide3",
        "untitled",
    ]
    assert data["total"] == len(_DATA) + 1
    descending = await _list(client, sort="title", dir="desc", limit=100)
    assert descending["galleries"][-1]["id"] == ids["untitled"]


async def test_list_without_sort_or_dir_stays_added_at_descending(client, db_session):
    ids = await _seed(db_session)

    data = await _list(client, artist=ARTIST, limit=100)

    assert [g["id"] for g in data["galleries"]] == [ids[name] for name in _EXPECTED[("added_at", "desc")]]


async def test_list_pages_sort_without_dir_stays_descending_and_follows_dir_asc(client, db_session):
    one = await _gallery(db_session, "one", pages=1)
    three = await _gallery(db_session, "three", pages=3)
    two = await _gallery(db_session, "two", pages=2)

    default = await _list(client, sort="pages")
    ascending = await _list(client, sort="pages", dir="asc")

    assert [g["id"] for g in default["galleries"]] == [three, two, one]
    assert [g["id"] for g in ascending["galleries"]] == [one, two, three]


async def test_list_invalid_dir_is_rejected(client):
    response = await client.get(LIST_URL, params={"dir": "sideways"})

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# cursor mode
# ---------------------------------------------------------------------------


def _sign(payload: dict) -> str:
    from services.library_helpers import cursor_secret

    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    signature = hmac.new(cursor_secret(), encoded.encode(), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


# Cursors positioned ahead of every dated row, per (sort, direction).
_START = {
    ("added_at", "asc"): {"s": "added_at", "d": "asc", "v": "1900-01-01T00:00:00", "id": 0},
    ("added_at", "desc"): {"s": "added_at", "d": "desc", "v": "2999-01-01T00:00:00", "id": 10**9},
    ("posted_at", "asc"): {"s": "posted_at", "d": "asc", "v": "1900-01-01T00:00:00", "id": 0},
    ("posted_at", "desc"): {"s": "posted_at", "d": "desc", "v": "2999-01-01T00:00:00", "id": 10**9},
    ("title", "asc"): {"s": "title", "d": "asc", "v": "", "id": 0},
}


@pytest.mark.parametrize(("sort", "direction"), [key for key in _START if key[0] != "title"])
async def test_list_cursor_walk_follows_requested_direction(client, db_session, sort, direction):
    ids = await _seed(db_session)

    seen: list[int] = []
    cursor = _sign(_START[(sort, direction)])
    for _ in range(20):
        data = await _list(client, sort=sort, dir=direction, source="pixiv", limit=1, cursor=cursor)
        seen += [g["id"] for g in data["galleries"]]
        if not data["has_next"]:
            break
        cursor = data["next_cursor"]

    foreign = (await db_session.execute(text("SELECT id FROM galleries WHERE source_id = 'ss-foreign'"))).scalar_one()
    assert [gid for gid in seen if gid != foreign] == [ids[name] for name in _EXPECTED[(sort, direction)]]
    assert len(seen) == len(set(seen)) == len(_DATA) + 1


async def test_list_title_cursor_walk_without_artist_has_no_duplicates_or_gaps(client, db_session):
    await _seed(db_session)
    full = [g["id"] for g in (await _list(client, sort="title", dir="asc", limit=100))["galleries"]]

    seen: list[int] = []
    cursor = _sign(_START[("title", "asc")])
    for _ in range(20):
        data = await _list(client, sort="title", dir="asc", limit=1, cursor=cursor)
        seen += [g["id"] for g in data["galleries"]]
        if not data["has_next"]:
            break
        cursor = data["next_cursor"]

    assert seen == full


@pytest.mark.parametrize(("issued", "requested"), [("asc", "desc"), ("desc", "asc")])
async def test_list_cursor_direction_mismatch_is_rejected(client, db_session, issued, requested):
    await _seed(db_session)
    first = await _list(client, sort="added_at", dir=issued, limit=1, cursor=_sign(_START[("added_at", issued)]))
    assert first["next_cursor"]

    same = await client.get(LIST_URL, params={"sort": "added_at", "dir": issued, "cursor": first["next_cursor"]})
    other = await client.get(LIST_URL, params={"sort": "added_at", "dir": requested, "cursor": first["next_cursor"]})

    assert same.status_code == 200, same.text
    assert other.status_code == 400
    assert "direction" in other.json()["detail"]


async def test_list_cursor_without_direction_counts_as_desc(client, db_session):
    await _seed(db_session)
    legacy = _sign({"s": "added_at", "v": "2025-01-04T00:00:00", "id": 10**9})

    default = await client.get(LIST_URL, params={"cursor": legacy})
    ascending = await client.get(LIST_URL, params={"cursor": legacy, "dir": "asc"})

    assert default.status_code == 200, default.text
    assert ascending.status_code == 400


async def test_list_artist_title_with_cursor_is_rejected_but_title_alone_accepts_it(client, db_session):
    await _seed(db_session)
    cursor = _sign(_START[("title", "asc")])

    with_artist = await client.get(LIST_URL, params={"artist": ARTIST, "sort": "title", "dir": "asc", "cursor": cursor})
    without_artist = await client.get(LIST_URL, params={"sort": "title", "dir": "asc", "cursor": cursor})

    assert with_artist.status_code == 400
    assert "page" in with_artist.json()["detail"]
    assert without_artist.status_code == 200, without_artist.text
