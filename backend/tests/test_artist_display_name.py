"""One artist-name rule everywhere: uploader, then the account gallery's title, then the decoded id.

Weibo and Facebook account galleries carry no uploader, so the artist used to be
shown as its raw id (``1760610310``, ``%E6%AD%A7...``) although the gallery title
holds the real name. Explorer roots did not use the rule at all.
"""

import pytest
from sqlalchemy import text

from services.library_helpers import artist_display_name


async def _gallery(db_session, source, source_id, title, artist_id=None, uploader=None):
    await db_session.execute(
        text(
            "INSERT INTO galleries (source, source_id, title, download_status, tags_array, artist_id, uploader) "
            "VALUES (:s, :sid, :t, 'completed', '[]', :aid, :u)"
        ),
        {"s": source, "sid": source_id, "t": title, "aid": artist_id, "u": uploader},
    )
    await db_session.commit()


# ── pure rule ──


def test_account_title_is_used_when_there_is_no_uploader():
    assert artist_display_name("weibo:1760610310", None, "Storyteller桐子") == "Storyteller桐子"


def test_account_title_equal_to_raw_id_falls_back_to_the_id():
    assert artist_display_name("weibo:1760610310", None, "1760610310") == "1760610310"


def test_percent_encoded_handle_is_decoded_when_no_name_exists():
    assert artist_display_name("facebook:%E6%AD%A7%E7%8C%AB_7mmm", None, None) == "歧猫_7mmm"


def test_title_equal_to_encoded_id_still_falls_back_to_decoded_id():
    assert artist_display_name("facebook:%E6%AD%A7", None, "%E6%AD%A7") == "歧"


@pytest.mark.parametrize("raw", ["100%fun", "50%ab"])
def test_invalid_percent_sequence_is_kept_as_stored(raw):
    assert artist_display_name(f"weibo:{raw}", None, None) == raw


def test_uploader_wins_over_account_title():
    assert artist_display_name("pixiv:1", "Uploader", "Title") == "Uploader"


def test_blank_uploader_does_not_win_over_account_title():
    assert artist_display_name("weibo:1", "   ", "Title") == "Title"


def test_uploader_is_never_percent_decoded():
    assert artist_display_name("weibo:1", "100%25 fan", None) == "100%25 fan"


def test_ehentai_keeps_raw_name_even_with_uploader_and_title():
    assert artist_display_name("ehentai:some artist", "Uploader", "Title") == "some artist"


def test_no_artist_id_uses_stripped_uploader():
    assert artist_display_name(None, "  Bob ", "Title") == "Bob"


# ── endpoints: one account gallery, one name ──


async def test_list_summary_detail_and_search_agree_on_account_gallery_title(client, db_session):
    await _gallery(db_session, "weibo", "1760610310", "Storyteller桐子", "weibo:1760610310")
    aid = "weibo:1760610310"

    listed = (await client.get("/api/library/artists")).json()["artists"]
    summary = (await client.get(f"/api/library/artists/{aid}/summary")).json()
    detail = (await client.get("/api/library/galleries/weibo/1760610310")).json()
    searched = (await client.get("/api/search/")).json()["items"]

    assert [a["artist_name"] for a in listed] == ["Storyteller桐子"]
    assert summary["artist_name"] == "Storyteller桐子"
    assert detail["artist_name"] == "Storyteller桐子"
    assert [i["artist_name"] for i in searched] == ["Storyteller桐子"]


async def test_work_gallery_title_is_never_used_as_artist_name(client, db_session):
    await _gallery(db_session, "weibo", "9001", "Some post title", "weibo:1760610310")

    listed = (await client.get("/api/library/artists")).json()["artists"]
    summary = (await client.get("/api/library/artists/weibo:1760610310/summary")).json()
    detail = (await client.get("/api/library/galleries/weibo/9001")).json()

    assert listed[0]["artist_name"] == "1760610310"
    assert summary["artist_name"] == "1760610310"
    assert detail["artist_name"] == "1760610310"


async def test_list_q_finds_artist_by_account_title(client, db_session):
    await _gallery(db_session, "weibo", "1", "Storyteller桐子", "weibo:1")
    await _gallery(db_session, "weibo", "2", "Someone Else", "weibo:2")

    found = (await client.get("/api/library/artists", params={"q": "桐子"})).json()

    assert [a["artist_id"] for a in found["artists"]] == ["weibo:1"]
    assert found["total"] == 1


@pytest.mark.parametrize("q", ["%", "_"])
async def test_list_q_treats_wildcards_in_account_title_literally(client, db_session, q):
    await _gallery(db_session, "weibo", "1", "plain name", "weibo:1")
    await _gallery(db_session, "weibo", "2", "100%_real", "weibo:2")

    found = (await client.get("/api/library/artists", params={"q": q})).json()

    assert [a["artist_id"] for a in found["artists"]] == ["weibo:2"]


async def test_explorer_roots_artist_name_uses_uploader_and_keeps_id(client, db_session):
    await _gallery(db_session, "pixiv", "500", "Work", "pixiv:123", uploader="Pixiv Person")
    await _gallery(db_session, "weibo", "77", "Weibo Name", "weibo:77")

    items = (await client.get("/api/explorer/roots")).json()["virtual"]["artists"]["items"]
    by_id = {i["id"]: i["name"] for i in items}

    assert by_id == {"pixiv:123": "Pixiv Person", "weibo:77": "Weibo Name"}


async def test_followed_unnamed_subscription_uses_account_gallery_title(client, db_session):
    url = "https://weibo.com/u/1760610310"
    await db_session.execute(
        text(
            "INSERT INTO subscriptions (user_id, source, source_id, name, url, auto_download) "
            "VALUES (1, 'weibo', '1760610310', NULL, :u, 0)"
        ),
        {"u": url},
    )
    await db_session.execute(
        text(
            "INSERT INTO galleries (source, source_id, title, download_status, tags_array, artist_id, source_url) "
            "VALUES ('weibo', '1760610310', 'Storyteller桐子', 'completed', '[]', 'weibo:1760610310', :u)"
        ),
        {"u": url},
    )
    await db_session.commit()

    artists = (await client.get("/api/artists/followed")).json()["artists"]

    assert artists[0]["artist_name"] == "Storyteller桐子"


async def test_followed_unnamed_subscription_without_gallery_gives_decoded_id(client, db_session):
    await db_session.execute(
        text(
            "INSERT INTO subscriptions (user_id, source, source_id, name, url, auto_download) "
            "VALUES (1, 'facebook', '%E6%AD%A7', NULL, 'https://facebook.com/x', 0)"
        )
    )
    await db_session.commit()

    artists = (await client.get("/api/artists/followed")).json()["artists"]

    assert artists[0]["artist_name"] == "歧"


async def test_followed_subscription_name_still_wins(client, db_session):
    await db_session.execute(
        text(
            "INSERT INTO subscriptions (user_id, source, source_id, name, url, auto_download) "
            "VALUES (1, 'weibo', '5', 'Chosen', 'https://weibo.com/u/5', 0)"
        )
    )
    await db_session.commit()

    artists = (await client.get("/api/artists/followed")).json()["artists"]

    assert artists[0]["artist_name"] == "Chosen"
