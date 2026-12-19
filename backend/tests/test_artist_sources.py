"""GET /api/library/artists/sources: the sites offered by the artists page source filter."""

from sqlalchemy import text

URL = "/api/library/artists/sources"


async def _gallery(db_session, artist_id, *, source="pixiv", visibility="public", owner=None, deleted_at=None):
    await db_session.execute(
        text(
            "INSERT INTO galleries (source, source_id, title, download_status, tags_array, artist_id, "
            "visibility, created_by_user_id, deleted_at) "
            "VALUES (:source, (SELECT 'as-' || COUNT(*) FROM galleries), 'Work', 'completed', '[]', :aid, "
            ":vis, :owner, :deleted)"
        ),
        {"source": source, "aid": artist_id, "vis": visibility, "owner": owner, "deleted": deleted_at},
    )
    await db_session.commit()


async def _sources(client):
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    return response.json()["sources"]


async def test_artist_sources_empty_library_returns_empty_list(client):
    assert await _sources(client) == []


async def test_artist_sources_lists_each_artist_site_once_in_order(client, db_session):
    await _gallery(db_session, "weibo:1", source="weibo")
    await _gallery(db_session, "fanbox:a", source="fanbox")
    await _gallery(db_session, "fanbox:b", source="fanbox")
    await _gallery(db_session, "local:some: name", source="local")

    assert await _sources(client) == ["fanbox", "local", "weibo"]


async def test_artist_sources_skips_galleries_that_name_no_filterable_artist(client, db_session):
    """No artist_id, or one without a site prefix, can never match the ``source:`` filter."""
    await _gallery(db_session, None, source="hentaicosplay")
    await _gallery(db_session, "bare_name", source="weibo")
    await _gallery(db_session, "pixiv:1")

    assert await _sources(client) == ["pixiv"]


async def test_artist_sources_every_entry_filters_to_at_least_one_artist(client, db_session):
    """The site comes from artist_id, not Gallery.source, because that is what the filter matches."""
    await _gallery(db_session, "twitter:moved", source="local")

    sources = await _sources(client)
    assert sources == ["twitter"]
    listed = await client.get("/api/library/artists", params={"source": sources[0]})
    assert [a["artist_id"] for a in listed.json()["artists"]] == ["twitter:moved"]


async def test_artist_sources_hides_private_and_trashed_galleries_from_member(make_client, db_session):
    await _gallery(db_session, "pixiv:public", owner=1)
    await _gallery(db_session, "fanbox:private", source="fanbox", visibility="private", owner=1)
    await _gallery(db_session, "weibo:trashed", source="weibo", deleted_at="2026-01-01 00:00:00")

    async with make_client(user_id=2, role="member") as member:
        assert await _sources(member) == ["pixiv"]
    async with make_client(user_id=1, role="admin") as admin:
        assert await _sources(admin) == ["fanbox", "pixiv"]


async def test_artist_sources_requires_login(unauthed_client):
    assert (await unauthed_client.get(URL)).status_code == 401
