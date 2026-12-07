"""A Pixiv author is one account, ``("pixiv", "user:{id}")``, wherever it is looked up.

The author-collection gallery is keyed ``user:{id}``. Subscriptions used to
store the bare id (or nothing, for one added by URL), and the shared account
helper did not recognise Pixiv author URLs at all, so a gallery could not find
its subscription and two spellings of one author became two subscriptions.
"""

import importlib
from unittest.mock import patch

import pytest
from sqlalchemy import select, text

from db.models import Subscription
from services.download_mode import find_gallery_subscription
from services.url_identity import account_gallery_key
from tests._download_stop_support import add_gallery, add_subscription

AUTHOR_URL = "https://www.pixiv.net/users/4270386"
ACCOUNT = ("pixiv", "user:4270386")


@pytest.fixture(autouse=True)
def _collection_routes_use_test_db(db_session_factory):
    with patch("plugins.builtin.pixiv._browse_collection.async_session", db_session_factory):
        yield


async def _ensure_user(db_session, user_id: int = 1) -> None:
    await db_session.execute(
        text("INSERT OR IGNORE INTO users (id, username, password_hash, role) VALUES (:id, :u, 'x', 'admin')"),
        {"id": user_id, "u": f"pixiv_user_{user_id}"},
    )
    await db_session.commit()


@pytest.mark.parametrize(
    "url",
    [
        AUTHOR_URL,
        "https://pixiv.net/users/4270386",
        "http://www.pixiv.net/users/4270386/",
        "https://www.pixiv.net/en/users/4270386/illustrations",
    ],
)
def test_account_gallery_key_maps_every_pixiv_author_spelling_to_the_collection_key(url):
    assert account_gallery_key(url) == ACCOUNT


def test_account_gallery_key_pixiv_artwork_url_is_not_an_author_account():
    assert account_gallery_key("https://www.pixiv.net/artworks/109447288") is None


async def test_find_gallery_subscription_finds_pixiv_author_subscription_without_a_linking_job(db_session):
    """No job links them (the gallery came from a manual sync, or the job
    history was cleared): the gallery page showed no subscription and a
    gallery update bypassed a paused one."""
    gallery = await add_gallery(
        db_session, source="pixiv", source_id="user:4270386", source_url=AUTHOR_URL, download_status="complete"
    )
    sub = await add_subscription(db_session, url=AUTHOR_URL, source="pixiv", source_id="user:4270386")

    found = await find_gallery_subscription(db_session, gallery.id, 1)

    assert found is not None and found.id == sub.id


async def test_find_gallery_subscription_matches_pixiv_subscription_added_by_url_before_its_first_sync(db_session):
    """A subscription added by URL has no source_id until its first sync; it
    is still the author's subscription."""
    gallery = await add_gallery(
        db_session, source="pixiv", source_id="user:4270386", source_url=AUTHOR_URL, download_status="complete"
    )
    sub = await add_subscription(db_session, url="https://pixiv.net/users/4270386", source="pixiv")

    found = await find_gallery_subscription(db_session, gallery.id, 1)

    assert found is not None and found.id == sub.id


async def test_create_subscription_with_another_pixiv_author_spelling_reuses_the_existing_one(client, db_session):
    """Two spellings became two subscriptions syncing one gallery; the second
    to start failed with "Author collection sync already active"."""
    await _ensure_user(db_session)
    existing = await add_subscription(db_session, url=AUTHOR_URL, source="pixiv", source_id="user:4270386")

    resp = await client.post("/api/subscriptions/", json={"url": "https://pixiv.net/en/users/4270386"})

    assert resp.status_code == 200
    assert resp.json()["id"] == existing.id
    assert resp.json()["duplicate"] is True
    count = len((await db_session.execute(select(Subscription.id))).scalars().all())
    assert count == 1


async def test_author_page_sees_a_pixiv_subscription_added_with_another_spelling(client, db_session):
    await _ensure_user(db_session)
    sub = await add_subscription(
        db_session, url="https://pixiv.net/users/4270386", source="pixiv", source_id="user:4270386"
    )

    resp = await client.get("/api/pixiv/user/4270386/collection")

    assert resp.status_code == 200
    assert resp.json()["subscribed"] is True
    assert resp.json()["subscription_id"] == sub.id


async def test_author_page_unsubscribe_removes_a_subscription_added_with_another_spelling(client, db_session):
    await _ensure_user(db_session)
    await add_subscription(db_session, url="https://pixiv.net/users/4270386", source="pixiv", source_id="user:4270386")

    resp = await client.delete("/api/pixiv/user/4270386/collection/subscription")

    assert resp.status_code == 200
    assert (await db_session.execute(select(Subscription.id))).scalars().all() == []


async def test_artist_unfollow_by_library_artist_key_matches_pixiv_account_subscription(client, db_session):
    """The artist page names a Pixiv author ``pixiv:{id}``; the subscription
    now stores ``user:{id}`` and has no gallery yet to match by URL."""
    await _ensure_user(db_session)
    await add_subscription(db_session, url=AUTHOR_URL, source="pixiv", source_id="user:4270386")

    resp = await client.delete("/api/artists/follow/pixiv:4270386?source=pixiv")

    assert resp.status_code == 200
    assert (await db_session.execute(select(Subscription.id))).scalars().all() == []


def test_pixiv_account_migration_rewrites_bare_and_missing_ids_in_single_statements():
    """Postgres-only SQL (regex); rehearsed on a real database. This pins its shape."""
    migration = importlib.import_module("migrations.versions.0040_pixiv_subscription_account_id")
    statements = []

    class _Op:
        @staticmethod
        def execute(stmt):
            statements.append(stmt)

    migration.op = _Op
    migration.upgrade()
    upgrade_sql = list(statements)
    statements.clear()
    migration.downgrade()

    assert migration.down_revision == "0039"
    assert all(";" not in stmt for stmt in upgrade_sql + statements)
    # op.execute runs each string through text(): a regex "(?:en/)" read as a
    # bind parameter ":en" and failed the deploy's migrate step.
    assert all(not text(stmt).compile().params for stmt in upgrade_sql + statements)
    assert any("'user:' ||" in stmt and "source_id IS NULL" in stmt for stmt in upgrade_sql)
    assert any("'user:%'" in stmt for stmt in statements)
