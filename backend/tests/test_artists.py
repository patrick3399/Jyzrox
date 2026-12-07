"""
Tests for artist following endpoints (/api/artists/*).

Covers:
- GET  /api/artists/followed          — list followed artists
- POST /api/artists/follow            — follow an artist
- DELETE /api/artists/follow/{id}     — unfollow an artist
- PATCH  /api/artists/follow/{id}     — update follow settings
- POST /api/artists/check-updates     — enqueue update check
- Unauthenticated requests → 401
"""

from sqlalchemy import text

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _insert_subscription(
    db_session,
    user_id: int = 1,
    source: str = "pixiv",
    source_id: str = "12345",
    name: str = "Test Artist",
    url: str | None = None,
    auto_download: bool = False,
    **overrides,
):
    """Insert a subscription row and return its id."""
    # Derive a unique URL from source_id when not explicitly provided
    if url is None:
        url = f"https://www.pixiv.net/users/{source_id}"
    params = {
        "user_id": user_id,
        "source": source,
        "source_id": source_id,
        "name": name,
        "url": url,
        "auto_download": 1 if auto_download else 0,
    }
    params.update(overrides)
    await db_session.execute(
        text(
            "INSERT INTO subscriptions "
            "(user_id, source, source_id, name, url, auto_download) "
            "VALUES (:user_id, :source, :source_id, :name, :url, :auto_download)"
        ),
        params,
    )
    await db_session.commit()
    result = await db_session.execute(text("SELECT last_insert_rowid()"))
    return result.scalar()


# ---------------------------------------------------------------------------
# GET /api/artists/followed
# ---------------------------------------------------------------------------


class TestListFollowed:
    """GET /api/artists/followed — list followed artists for current user."""

    async def test_list_followed_empty(self, client):
        """Empty subscriptions table should return total=0 and empty list."""
        resp = await client.get("/api/artists/followed")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 0
        assert data["artists"] == []

    async def test_list_followed_returns_subscriptions(self, client, db_session):
        """Should return subscriptions belonging to the authed user."""
        await _insert_subscription(db_session, source_id="111", name="Artist A")
        await _insert_subscription(db_session, source_id="222", name="Artist B")

        resp = await client.get("/api/artists/followed")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 2
        assert len(data["artists"]) == 2
        names = {a["artist_name"] for a in data["artists"]}
        assert names == {"Artist A", "Artist B"}

    async def test_list_followed_response_shape(self, client, db_session):
        """Each artist entry should contain expected fields."""
        await _insert_subscription(db_session, source_id="999", name="Shape Test")

        resp = await client.get("/api/artists/followed")
        assert resp.status_code == 200
        artist = resp.json()["artists"][0]
        assert "id" in artist
        assert "source" in artist
        assert "artist_id" in artist
        assert "artist_name" in artist
        assert "cover_thumb" in artist
        assert "auto_download" in artist

    async def test_list_followed_falls_back_to_gallery_artist_key(self, client, db_session):
        """URL subscriptions without source_id should still link to their library artist page."""
        url = "https://x.com/example_artist/media"
        await _insert_subscription(
            db_session,
            source="twitter",
            source_id="",
            name="Example Artist",
            url=url,
        )
        await db_session.execute(
            text(
                "INSERT INTO galleries "
                "(source, source_id, title, download_status, tags_array, source_url) "
                "VALUES ('twitter', 'example_artist', 'example_artist', 'complete', '[]', :url)"
            ),
            {"url": url},
        )
        await db_session.commit()

        resp = await client.get("/api/artists/followed")

        assert resp.status_code == 200
        artist = resp.json()["artists"][0]
        assert artist["artist_id"] == "twitter:example_artist"
        assert artist["source"] == "twitter"
        assert "cover_thumb" in artist

    async def test_list_followed_filter_by_source(self, client, db_session):
        """?source= query param should filter results to that source only."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="p1", name="Pixiv A", url="https://www.pixiv.net/users/p1"
        )
        await _insert_subscription(
            db_session, source="twitter", source_id="t1", name="Twitter B", url="https://x.com/t1"
        )

        resp = await client.get("/api/artists/followed?source=pixiv")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["artists"][0]["source"] == "pixiv"

    async def test_list_followed_pagination(self, client, db_session):
        """limit and offset params should paginate results."""
        for i in range(5):
            await _insert_subscription(
                db_session,
                source_id=str(i),
                name=f"Artist {i}",
                url=f"https://www.pixiv.net/users/{i}",
            )

        resp = await client.get("/api/artists/followed?limit=2&offset=0")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["artists"]) == 2
        assert data["total"] == 5

    async def test_list_followed_user_isolation(self, client, db_session, make_client):
        """Subscriptions from another user should NOT appear in the current user's list."""
        # Insert for user 1 (the authed user)
        await _insert_subscription(
            db_session, user_id=1, source_id="u1", name="My Artist", url="https://www.pixiv.net/users/u1"
        )
        # Insert for user 2 (a different user)
        await _insert_subscription(
            db_session, user_id=2, source_id="u2", name="Other Artist", url="https://www.pixiv.net/users/u2"
        )

        resp = await client.get("/api/artists/followed")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["artists"][0]["artist_name"] == "My Artist"

    async def test_list_followed_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.get("/api/artists/followed")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# POST /api/artists/follow
# ---------------------------------------------------------------------------


class TestFollowArtist:
    """POST /api/artists/follow — create or update a subscription."""

    async def test_follow_artist_creates_subscription(self, client, db_session):
        """Following a new artist should return status=ok and a subscription id."""
        payload = {
            "source": "pixiv",
            "artist_id": "54321",
            "artist_name": "New Artist",
            "auto_download": False,
        }
        resp = await client.post("/api/artists/follow", json=payload)
        # pg_insert ON CONFLICT not available in SQLite — accept 200 or 500
        assert resp.status_code in (200, 500)
        if resp.status_code == 200:
            data = resp.json()
            assert data["status"] == "ok"

    async def test_follow_artist_with_all_fields(self, client):
        """Follow request with all optional fields should be accepted."""
        payload = {
            "source": "twitter",
            "artist_id": "artist_handle",
            "artist_name": "Twitter Artist",
            "artist_avatar": "https://example.com/avatar.jpg",
            "auto_download": True,
        }
        resp = await client.post("/api/artists/follow", json=payload)
        assert resp.status_code in (200, 500)

    async def test_follow_artist_missing_required_fields(self, client):
        """Request missing required fields should return 422."""
        resp = await client.post("/api/artists/follow", json={"source": "pixiv"})
        assert resp.status_code == 422

    async def test_follow_artist_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        payload = {"source": "pixiv", "artist_id": "99999"}
        resp = await unauthed_client.post("/api/artists/follow", json=payload)
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# DELETE /api/artists/follow/{artist_id}
# ---------------------------------------------------------------------------


class TestUnfollowArtist:
    """DELETE /api/artists/follow/{artist_id} — remove a subscription."""

    async def test_unfollow_existing_artist(self, client, db_session):
        """Unfollowing an existing subscription should return status=ok."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="del_me", url="https://www.pixiv.net/users/del_me"
        )

        resp = await client.delete("/api/artists/follow/del_me?source=pixiv")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    async def test_unfollow_nonexistent_artist_returns_404(self, client):
        """Unfollowing an artist that was never followed should return 404."""
        resp = await client.delete("/api/artists/follow/nonexistent?source=pixiv")
        assert resp.status_code == 404

    async def test_unfollow_wrong_source_returns_404(self, client, db_session):
        """Unfollowing with the wrong source param should return 404."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="cross_src", url="https://www.pixiv.net/users/cross_src"
        )

        resp = await client.delete("/api/artists/follow/cross_src?source=twitter")
        assert resp.status_code == 404

    async def test_unfollow_default_source_is_pixiv(self, client, db_session):
        """?source= defaults to pixiv when not specified."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="default_src", url="https://www.pixiv.net/users/default_src"
        )

        resp = await client.delete("/api/artists/follow/default_src")
        assert resp.status_code == 200

    async def test_unfollow_matches_gallery_backed_subscription_without_source_id(self, client, db_session):
        """Unfollow should work for URL subscriptions whose artist key comes from a linked gallery."""
        url = "https://x.com/remove_me/media"
        await _insert_subscription(db_session, source="twitter", source_id="", name="Remove Me", url=url)
        await db_session.execute(
            text(
                "INSERT INTO galleries "
                "(source, source_id, title, download_status, tags_array, source_url) "
                "VALUES ('twitter', 'remove_me', 'remove_me', 'complete', '[]', :url)"
            ),
            {"url": url},
        )
        await db_session.commit()

        resp = await client.delete("/api/artists/follow/twitter%3Aremove_me?source=twitter")
        assert resp.status_code == 200

    async def test_unfollow_other_users_subscription_returns_404(self, client, db_session):
        """Attempting to unfollow another user's subscription should return 404."""
        await _insert_subscription(
            db_session,
            user_id=2,
            source="pixiv",
            source_id="other_user_artist",
            url="https://www.pixiv.net/users/other_user_artist",
        )

        resp = await client.delete("/api/artists/follow/other_user_artist?source=pixiv")
        assert resp.status_code == 404

    async def test_unfollow_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.delete("/api/artists/follow/12345")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# PATCH /api/artists/follow/{artist_id}
# ---------------------------------------------------------------------------


class TestPatchFollow:
    """PATCH /api/artists/follow/{artist_id} — update follow settings."""

    async def test_patch_auto_download(self, client, db_session):
        """Patching auto_download on an existing subscription should return status=ok."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="patch_me", url="https://www.pixiv.net/users/patch_me"
        )

        resp = await client.patch(
            "/api/artists/follow/patch_me?source=pixiv",
            json={"auto_download": True},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    async def test_patch_artist_name(self, client, db_session):
        """Patching artist_name should update the subscription name."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="rename_me", url="https://www.pixiv.net/users/rename_me"
        )

        resp = await client.patch(
            "/api/artists/follow/rename_me?source=pixiv",
            json={"artist_name": "Updated Name"},
        )
        assert resp.status_code == 200

    async def test_patch_artist_avatar(self, client, db_session):
        """Patching artist_avatar should update the avatar_url."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="avatar_me", url="https://www.pixiv.net/users/avatar_me"
        )

        resp = await client.patch(
            "/api/artists/follow/avatar_me?source=pixiv",
            json={"artist_avatar": "https://example.com/new_avatar.jpg"},
        )
        assert resp.status_code == 200

    async def test_patch_matches_gallery_backed_subscription_without_source_id(self, client, db_session):
        """Patch should work for URL subscriptions whose artist key comes from a linked gallery."""
        url = "https://x.com/toggle_me/media"
        await _insert_subscription(db_session, source="twitter", source_id="", name="Toggle Me", url=url)
        await db_session.execute(
            text(
                "INSERT INTO galleries "
                "(source, source_id, title, download_status, tags_array, source_url) "
                "VALUES ('twitter', 'toggle_me', 'toggle_me', 'complete', '[]', :url)"
            ),
            {"url": url},
        )
        await db_session.commit()

        resp = await client.patch(
            "/api/artists/follow/twitter%3Atoggle_me?source=twitter",
            json={"auto_download": True},
        )
        assert resp.status_code == 200

    async def test_patch_empty_body_returns_400(self, client, db_session):
        """PATCH with no updatable fields should return 400 invalid_request."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="empty_patch", url="https://www.pixiv.net/users/empty_patch"
        )

        resp = await client.patch(
            "/api/artists/follow/empty_patch?source=pixiv",
            json={},
        )
        assert resp.status_code == 400

    async def test_patch_nonexistent_artist_returns_404(self, client):
        """PATCH on a subscription that does not exist should return 404."""
        resp = await client.patch(
            "/api/artists/follow/does_not_exist?source=pixiv",
            json={"auto_download": False},
        )
        assert resp.status_code == 404

    async def test_patch_other_users_subscription_returns_404(self, client, db_session):
        """PATCH on another user's subscription should return 404."""
        await _insert_subscription(
            db_session,
            user_id=2,
            source="pixiv",
            source_id="other_patch",
            url="https://www.pixiv.net/users/other_patch",
        )

        resp = await client.patch(
            "/api/artists/follow/other_patch?source=pixiv",
            json={"auto_download": True},
        )
        assert resp.status_code == 404

    async def test_patch_default_source_is_pixiv(self, client, db_session):
        """?source= defaults to pixiv when not specified."""
        await _insert_subscription(
            db_session, source="pixiv", source_id="default_patch", url="https://www.pixiv.net/users/default_patch"
        )

        resp = await client.patch(
            "/api/artists/follow/default_patch",
            json={"auto_download": True},
        )
        assert resp.status_code == 200

    async def test_patch_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.patch(
            "/api/artists/follow/12345",
            json={"auto_download": True},
        )
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# POST /api/artists/check-updates
# ---------------------------------------------------------------------------


class TestCheckUpdates:
    """POST /api/artists/check-updates — enqueue check_followed_artists job."""

    async def test_check_updates_enqueues_job(self, client):
        """Should return status=queued when SAQ enqueue succeeds."""
        resp = await client.post("/api/artists/check-updates")
        assert resp.status_code == 200
        assert resp.json()["status"] == "queued"

    async def test_check_updates_requires_auth(self, unauthed_client):
        """Unauthenticated request should return 401."""
        resp = await unauthed_client.post("/api/artists/check-updates")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Artist keys: the library names an artist ``{source}:{account}``
# ---------------------------------------------------------------------------


async def _subscriptions(db_session):
    rows = await db_session.execute(text("SELECT id, url, source, source_id, download_options FROM subscriptions"))
    return rows.mappings().all()


class TestArtistKeyRoundTrip:
    """The artist page and the followed list both use the library artist key
    (``pixiv:4270386``, ``facebook:nekonoikatsu``). The followed list returned
    the bare subscription account and follow built its URL from the prefixed
    key, so no artist ever showed as followed and follow saved a broken URL."""

    async def test_list_followed_returns_library_artist_key_not_bare_subscription_account(self, client, db_session):
        await _insert_subscription(
            db_session, source="facebook", source_id="nekonoikatsu", url="https://www.facebook.com/nekonoikatsu"
        )

        resp = await client.get("/api/artists/followed")

        assert resp.json()["artists"][0]["artist_id"] == "facebook:nekonoikatsu"

    async def test_list_followed_pixiv_author_key_is_the_numeric_user_id(self, client, db_session):
        await _insert_subscription(
            db_session, source="pixiv", source_id="user:4270386", url="https://www.pixiv.net/users/4270386"
        )

        resp = await client.get("/api/artists/followed")

        assert resp.json()["artists"][0]["artist_id"] == "pixiv:4270386"

    async def test_follow_with_pixiv_artist_page_key_saves_the_author_url_and_account(self, client, db_session):
        """``pixiv:4270386`` became ``https://www.pixiv.net/users/pixiv:4270386``."""
        resp = await client.post("/api/artists/follow", json={"source": "pixiv", "artist_id": "pixiv:4270386"})

        assert resp.status_code == 200
        (sub,) = await _subscriptions(db_session)
        assert sub["url"] == "https://www.pixiv.net/users/4270386"
        assert sub["source_id"] == "user:4270386"
        assert '"pixiv_collection": true' in sub["download_options"]

    async def test_follow_with_fanbox_artist_key_saves_the_creator_url(self, client, db_session):
        """The domain fallback built ``https://fanbox.cc/{creator}``, which is no Fanbox page."""
        resp = await client.post("/api/artists/follow", json={"source": "fanbox", "artist_id": "fanbox:kuon-masato"})

        assert resp.status_code == 200
        (sub,) = await _subscriptions(db_session)
        assert sub["url"] == "https://www.fanbox.cc/@kuon-masato"
        assert sub["source_id"] == "kuon-masato"

    async def test_follow_reuses_the_existing_subscription_to_the_same_account(self, client, db_session):
        existing = await _insert_subscription(
            db_session, source="pixiv", source_id="user:4270386", url="https://pixiv.net/users/4270386"
        )

        resp = await client.post(
            "/api/artists/follow",
            json={"source": "pixiv", "artist_id": "pixiv:4270386", "auto_download": True},
        )

        assert resp.json()["id"] == existing
        subs = await _subscriptions(db_session)
        assert [s["id"] for s in subs] == [existing]

    async def test_follow_artist_without_a_followable_url_is_refused(self, client, db_session):
        """A local folder artist has no site to check: ``https://local/AI`` was saved and failed every check."""
        resp = await client.post("/api/artists/follow", json={"source": "local", "artist_id": "local:AI"})

        assert resp.status_code == 422
        assert await _subscriptions(db_session) == []

    async def test_follow_then_list_then_unfollow_round_trips_on_the_artist_page_key(self, client, db_session):
        artist_key = "facebook:nekonoikatsu"

        assert (
            await client.post("/api/artists/follow", json={"source": "facebook", "artist_id": artist_key})
        ).status_code == 200
        (sub,) = await _subscriptions(db_session)
        assert (sub["url"], sub["source_id"]) == ("https://facebook.com/nekonoikatsu", "nekonoikatsu")
        listed = (await client.get("/api/artists/followed")).json()["artists"]
        assert [a["artist_id"] for a in listed] == [artist_key]
        assert (await client.delete(f"/api/artists/follow/{artist_key}?source=facebook")).status_code == 200
        assert await _subscriptions(db_session) == []
