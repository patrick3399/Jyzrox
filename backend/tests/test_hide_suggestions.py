"""Hide suggestions: restricted API token, external endpoints and the clean-up API (ADR 0034)."""

import hashlib
import re
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.routing import iter_route_contexts
from sqlalchemy import text

from services.cas_paths import thumb_dir

_BASE = "/api/external/v1"
_SUGGESTION_ROUTES = {
    ("GET", f"{_BASE}/suggestions/images"),
    ("GET", f"{_BASE}/suggestions/images/{{image_id}}/thumbnail"),
    ("POST", f"{_BASE}/suggestions"),
}

# Gallery 10: owned by member 2. 11: private, owned by 3. 12: owned by 3, member 2
# reads it. 13: owned by member 2, trashed. 14: owned by 3, member 2 may edit it.
MINE, PRIVATE, READONLY, TRASHED, SHARED = 10, 11, 12, 13, 14
HIDDEN_FROM_MEMBER = (PRIVATE, READONLY, TRASHED)


def _sha(n: int) -> str:
    return f"{n:064x}"


@pytest.fixture(autouse=True)
def fs(tmp_path, monkeypatch):
    import services.cas_paths as cas_module

    for name, folder in (("data_cas_path", "cas"), ("data_library_path", "library"), ("data_thumbs_path", "thumbs")):
        monkeypatch.setattr(cas_module.settings, name, str(tmp_path / folder))
    return tmp_path


async def _exec(db, sql, **params):
    await db.execute(text(sql), params)


async def _image(db, image_id, gid, page, *, sha=None, hidden_at=None, hidden=False, external_path=None, size=100):
    sha = sha or _sha(image_id)
    await _exec(
        db,
        "INSERT OR IGNORE INTO blobs (sha256, file_size, media_type, extension, storage, width, height) "
        "VALUES (:s, :size, 'image', '.jpg', 'cas', 10, 20)",
        s=sha,
        size=size,
    )
    hidden = hidden or hidden_at is not None
    await _exec(
        db,
        "INSERT INTO images (id, gallery_id, page_num, filename, blob_sha256, external_path, visibility, hidden_at, "
        "source_position) VALUES (:id, :g, :p, :f, :s, :e, :v, :h, :sp)",
        id=image_id,
        g=gid,
        p=-image_id if hidden else page,
        f=f"{image_id}.jpg",
        s=sha,
        e=external_path,
        v="user_hidden" if hidden else "active",
        h=hidden_at,
        sp=page if hidden else None,
    )


@pytest.fixture
async def data(db_session):
    """Users 1 admin, 2 member, 3 member, 4 viewer; image ids are gallery id * 10 + page."""
    db = db_session
    for uid, role in ((1, "admin"), (2, "member"), (3, "member"), (4, "viewer")):
        await _exec(
            db, "INSERT INTO users (id, username, password_hash, role) VALUES (:i, :u, 'x', :r)",
            i=uid, u=f"u{uid}", r=role,
        )  # fmt: skip
    for gid, owner, visibility, deleted in (
        (MINE, 2, "private", None),
        (PRIVATE, 3, "private", None),
        (READONLY, 3, "private", None),
        (TRASHED, 2, "private", "2026-01-01 00:00:00"),
        (SHARED, 3, "private", None),
    ):
        await _exec(
            db,
            "INSERT INTO galleries (id, source, source_id, title, visibility, created_by_user_id, deleted_at, pages) "
            "VALUES (:i, :src, :sid, :t, :v, :o, :d, 3)",
            i=gid,
            src="twitter" if gid == SHARED else "instagram",
            sid=f"g{gid}",
            t=f"G{gid}",
            v=visibility,
            o=owner,
            d=deleted,
        )
        for page in (1, 2, 3):
            await _image(db, gid * 10 + page, gid, page)
    await _exec(db, "INSERT INTO gallery_permissions (gallery_id, user_id, can_edit) VALUES (:g, 2, 0)", g=READONLY)
    await _exec(db, "INSERT INTO gallery_permissions (gallery_id, user_id, can_edit) VALUES (:g, 2, 1)", g=SHARED)
    await db.commit()
    return db


async def _token(db, user_id=2, scope="suggestions") -> dict:
    raw = f"tok-{uuid.uuid4().hex}"
    await _exec(
        db,
        "INSERT INTO api_tokens (id, user_id, token_hash, scope) VALUES (:i, :u, :h, :s)",
        i=str(uuid.uuid4()),
        u=user_id,
        h=hashlib.sha256(raw.encode()).hexdigest(),
        s=scope,
    )
    await db.commit()
    return {"X-API-Token": raw}


async def _post(ac, headers, *items):
    return await ac.post(
        f"{_BASE}/suggestions",
        headers=headers,
        json={"provider": "test", "items": [{"image_id": i, "score": s} for i, s in items]},
    )


async def _rows(db, sql):
    return (await db.execute(text(sql))).all()


# ── Token scope ───────────────────────────────────────────────────────


def _external_routes() -> list[tuple[str, str]]:
    import main

    return sorted(
        (method, context.path)
        for context in iter_route_contexts(main.app.routes)
        if context.path and context.path.startswith(_BASE)
        for method in (getattr(context, "methods", None) or ())
    )


async def test_suggestions_token_is_refused_on_every_other_external_route(ext_client, data):
    headers = await _token(data)
    routes = _external_routes()
    assert set(routes) >= _SUGGESTION_ROUTES
    assert len(routes) > len(_SUGGESTION_ROUTES)
    for method, path in routes:
        resp = await ext_client.request(method, re.sub(r"{[^}]+}", "1", path), headers=headers, json={})
        if (method, path) in _SUGGESTION_ROUTES:
            assert resp.status_code != 403, (method, path, resp.text)
        else:
            assert resp.status_code == 403, (method, path, resp.status_code, resp.text)


async def test_suggestions_token_is_refused_before_rate_limit_or_last_used(ext_client, data, mock_redis):
    headers = await _token(data)
    resp = await ext_client.get(f"{_BASE}/status", headers=headers)
    assert resp.status_code == 403
    mock_redis.incr.assert_not_awaited()
    assert (await _rows(data, "SELECT last_used_at FROM api_tokens"))[0][0] is None


async def test_suggestions_token_is_refused_by_rss(data, db_session_factory, make_client):
    headers = await _token(data)
    with patch("routers.rss.async_session", db_session_factory):
        async with make_client(user_id=2) as ac:
            resp = await ac.get("/api/rss/recent", params={"token": headers["X-API-Token"]})
    assert resp.status_code == 403


@pytest.mark.parametrize("scope", ["full", "suggestions"])
@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/suggestions/images"), ("GET", "/suggestions/images/101/thumbnail"), ("POST", "/suggestions")],
)
async def test_viewer_token_is_refused_on_suggestion_endpoints(ext_client, data, scope, method, path):
    headers = await _token(data, user_id=4, scope=scope)
    body = {"provider": "p", "items": [{"image_id": 101, "score": 1}]}
    resp = await ext_client.request(method, _BASE + path, headers=headers, json=body if method == "POST" else None)
    assert resp.status_code == 403


async def test_suggestion_endpoints_use_their_own_rate_limit_buckets(ext_client, data, mock_redis):
    headers = await _token(data)
    mock_redis.incr.return_value = 601
    assert (await ext_client.get(f"{_BASE}/suggestions/images", headers=headers)).status_code == 429
    assert mock_redis.incr.await_args.args[0].startswith("ratelimit:ext-suggest:")
    thumb = await ext_client.get(f"{_BASE}/suggestions/images/101/thumbnail", headers=headers)
    assert thumb.status_code == 404  # 601 is within the thumbnail budget
    assert mock_redis.incr.await_args.args[0].startswith("ratelimit:ext-thumb:")
    mock_redis.incr.return_value = 3001
    thumb = await ext_client.get(f"{_BASE}/suggestions/images/101/thumbnail", headers=headers)
    assert thumb.status_code == 429


async def test_create_token_scope_defaults_to_full_and_rejects_unknown(data, make_client):
    # SQLite has no uuidv7() or typed RETURNING, so the INSERT itself is faked.
    session = AsyncMock()
    session.execute.return_value = MagicMock(fetchone=MagicMock(return_value=MagicMock(id="t", created_at=None)))
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    async with make_client(user_id=2) as ac:
        with patch("routers.settings_tokens.async_session", factory):
            default = await ac.post("/api/settings/tokens", json={"name": "a"})
            narrow = await ac.post("/api/settings/tokens", json={"name": "b", "scope": "suggestions"})
            invalid = await ac.post("/api/settings/tokens", json={"name": "c", "scope": "admin"})
    assert default.json()["scope"] == "full"
    assert narrow.json()["scope"] == "suggestions"
    assert invalid.status_code == 422
    assert [call.args[1]["scope"] for call in session.execute.await_args_list] == ["full", "suggestions"]


async def test_list_tokens_returns_scope(data, make_client):
    await _token(data, scope="suggestions")
    await _exec(data, "UPDATE api_tokens SET created_at = NULL")
    await data.commit()
    async with make_client(user_id=2) as ac:
        listed = await ac.get("/api/settings/tokens")
    assert [t["scope"] for t in listed.json()["tokens"]] == ["suggestions"]


# ── External endpoints ────────────────────────────────────────────────


async def test_list_images_pages_by_id_over_editable_galleries_only(ext_client, data):
    headers = await _token(data)
    seen, after = [], 0
    while after is not None:
        body = (await ext_client.get(f"{_BASE}/suggestions/images?after_id={after}&limit=4", headers=headers)).json()
        seen += [item["image_id"] for item in body["items"]]
        after = body["next_after_id"]
    assert seen == [101, 102, 103, 141, 142, 143]
    only = (await ext_client.get(f"{_BASE}/suggestions/images?source=twitter", headers=headers)).json()
    assert [item["image_id"] for item in only["items"]] == [141, 142, 143]
    both = f"{_BASE}/suggestions/images?source=twitter&source=instagram"
    assert len((await ext_client.get(both, headers=headers)).json()["items"]) == 6


async def test_list_images_reports_decisions(ext_client, data):
    headers = await _token(data)
    await _exec(data, "UPDATE images SET visibility='user_hidden', page_num=-101, hidden_at='2026-05-01' WHERE id=101")
    await _exec(data, "INSERT INTO image_keeps (image_id, blob_sha256) VALUES (102, :s)", s=_sha(102))
    await _exec(data, "INSERT INTO image_keeps (image_id, blob_sha256) VALUES (103, :s)", s=_sha(999))
    await data.commit()
    await _post(ext_client, headers, (103, 0.2))
    items = (await ext_client.get(f"{_BASE}/suggestions/images?limit=3", headers=headers)).json()["items"]
    assert [(i["decision"], i["suggested"]) for i in items] == [
        ("hidden", False),
        ("kept", False),
        ("undecided", True),  # the keep was made for other content
    ]
    assert items[0]["decided_at"].startswith("2026-05-01")
    assert items[2]["decided_at"] is None
    assert items[0]["blob_sha256"] == _sha(101)
    assert items[0]["media_type"] == "image"


async def test_thumbnail_is_served_only_for_editable_images(ext_client, data):
    headers = await _token(data)
    for image_id in (101, 111, 121, 131, 141):
        directory = thumb_dir(_sha(image_id))
        directory.mkdir(parents=True)
        (directory / "thumb_360.webp").write_bytes(b"webp")
    ok = await ext_client.get(f"{_BASE}/suggestions/images/101/thumbnail", headers=headers)
    assert (ok.status_code, ok.content, ok.headers["content-type"]) == (200, b"webp", "image/webp")
    for image_id, status in ((141, 200), (111, 404), (121, 404), (131, 404), (102, 404), (999999, 404)):
        resp = await ext_client.get(f"{_BASE}/suggestions/images/{image_id}/thumbnail", headers=headers)
        assert resp.status_code == status, image_id


async def test_post_ignores_uneditable_inactive_and_kept_images_without_changing_any(ext_client, data):
    headers = await _token(data)
    await _exec(data, "UPDATE images SET visibility='user_hidden', page_num=-102 WHERE id=102")
    await _exec(data, "INSERT INTO image_keeps (image_id, blob_sha256) VALUES (103, :s)", s=_sha(103))
    await data.commit()
    before = await _rows(data, "SELECT * FROM images ORDER BY id")
    resp = await _post(ext_client, headers, *[(i, 0.95) for i in (101, 102, 103, 111, 121, 131, 999999)])
    assert resp.json() == {"accepted": 1, "withdrawn": 0, "ignored": 6}
    assert await _rows(data, "SELECT image_id FROM hide_suggestions") == [(101,)]
    assert await _rows(data, "SELECT * FROM images ORDER BY id") == before


async def test_post_latest_wins_and_null_score_withdraws(ext_client, data):
    headers = await _token(data)
    await _post(ext_client, headers, (101, 0.6))
    await _post(ext_client, headers, (101, 0.8))
    assert await _rows(data, "SELECT score FROM hide_suggestions") == [(0.8,)]
    resp = await _post(ext_client, headers, (101, None), (102, None), (111, None))
    assert resp.json() == {"accepted": 0, "withdrawn": 1, "ignored": 2}
    assert await _rows(data, "SELECT * FROM hide_suggestions") == []


async def test_post_ignores_items_judged_on_other_content(ext_client, data):
    headers = await _token(data)

    async def post(score, sha):
        item = {"image_id": 101, "score": score, "blob_sha256": sha}
        return await ext_client.post(f"{_BASE}/suggestions", headers=headers, json={"provider": "p", "items": [item]})

    assert (await post(0.9, _sha(999))).json() == {"accepted": 0, "withdrawn": 0, "ignored": 1}
    assert await _rows(data, "SELECT * FROM hide_suggestions") == []
    assert (await post(0.9, _sha(101))).json() == {"accepted": 1, "withdrawn": 0, "ignored": 0}
    assert (await post(0.5, None)).json() == {"accepted": 1, "withdrawn": 0, "ignored": 0}
    assert (await post(None, _sha(999))).json() == {"accepted": 0, "withdrawn": 0, "ignored": 1}
    assert await _rows(data, "SELECT score FROM hide_suggestions") == [(0.5,)]
    assert (await post(None, _sha(101))).json() == {"accepted": 0, "withdrawn": 1, "ignored": 0}


@pytest.mark.parametrize("sha", ["", "a" * 63, "a" * 65, "A" * 64, "g" * 64, 1])
async def test_post_rejects_a_malformed_blob_sha256(ext_client, data, sha):
    headers = await _token(data)
    item = {"image_id": 101, "score": 0.9, "blob_sha256": sha}
    resp = await ext_client.post(f"{_BASE}/suggestions", headers=headers, json={"provider": "p", "items": [item]})
    assert resp.status_code == 422


async def test_post_strips_control_characters_and_enforces_lengths(ext_client, data):
    headers = await _token(data)

    async def post(provider, reason, score=0.9):
        item = {"image_id": 101, "score": score, "reason": reason}
        return await ext_client.post(
            f"{_BASE}/suggestions", headers=headers, json={"provider": provider, "items": [item]}
        )

    assert (await post("cl\u0000ip\u202e", "fo\u001bod\n")).status_code == 200
    assert await _rows(data, "SELECT provider, reason FROM hide_suggestions") == [("clip", "food")]
    assert (await post("p" * 65, None)).status_code == 422
    assert (await post("\u0000", None)).status_code == 422
    assert (await post("p", "r" * 201)).status_code == 422
    assert (await post("p", None, score=1.5)).status_code == 422


# ── Clean-up API ──────────────────────────────────────────────────────


async def _suggest(db, image_id, score, sha=None):
    await _exec(
        db,
        "INSERT INTO hide_suggestions (image_id, blob_sha256, score, provider) VALUES (:i, :s, :sc, 'test')",
        i=image_id,
        s=sha or _sha(image_id),
        sc=score,
    )


@pytest.fixture
async def suggested(data):
    """Suggestions on every gallery, including the ones member 2 must never see."""
    for gid in (MINE, *HIDDEN_FROM_MEMBER, SHARED):
        await _suggest(data, gid * 10 + 1, 0.9)
    await _suggest(data, 102, 0.99)
    await _suggest(data, 103, 0.6)
    await data.commit()
    return data


async def test_summary_and_galleries_count_editable_galleries_only(suggested, make_client):
    async with make_client(user_id=2) as ac:
        summary = (await ac.get("/api/cleanup/summary")).json()
        galleries = (await ac.get("/api/cleanup/galleries")).json()
        wide = (await ac.get("/api/cleanup/summary?min_score=0.5")).json()
    assert (summary["suggested_images"], summary["suggested_galleries"]) == (3, 2)
    assert wide["suggested_images"] == 4
    assert galleries["total"] == 2
    assert [(g["gallery_id"], g["count"]) for g in galleries["items"]] == [(MINE, 2), (SHARED, 1)]
    assert galleries["items"][0]["source_id"] == "g10"


async def test_gallery_images_order_by_score_and_hide_existence(suggested, make_client):
    async with make_client(user_id=2) as ac:
        mine = (await ac.get(f"/api/cleanup/galleries/{MINE}/images?min_score=0.5&limit=2")).json()
        galleries = (await ac.get("/api/cleanup/galleries")).json()
        statuses = {
            gid: (await ac.get(f"/api/cleanup/galleries/{gid}/images")).status_code
            for gid in (*HIDDEN_FROM_MEMBER, 999)
        }
    listed = next(g for g in galleries["items"] if g["gallery_id"] == MINE)
    assert mine["gallery"] == {key: listed[key] for key in ("source", "source_id", "title")}
    assert mine["total"] == 3
    assert [(i["image_id"], i["score"]) for i in mine["items"]] == [(102, 0.99), (101, 0.9)]
    assert mine["items"][0]["width"] == 10
    assert mine["items"][0]["thumb_path"] is None
    assert statuses == {PRIVATE: 404, READONLY: 403, TRASHED: 404, 999: 404}


async def test_gallery_image_ids_mark_only_open_suggestions_of_editable_galleries(suggested, make_client):
    async with make_client(user_id=2) as ac:

        async def ids(gid, query=""):
            return (await ac.get(f"/api/cleanup/galleries/{gid}/image-ids{query}")).json()["image_ids"]

        assert await ids(MINE) == [101, 102]
        assert await ids(MINE, "?min_score=0.5") == [101, 102, 103]
        for gid in (*HIDDEN_FROM_MEMBER, 999):
            assert await ids(gid) == []
        await ac.post(f"/api/cleanup/galleries/{MINE}/decide", json={"hide_ids": [101], "keep_ids": [102]})
        assert await ids(MINE, "?min_score=0.5") == [103]


async def test_decide_and_undo_tell_open_gallery_pages_only_when_visibility_changed(suggested, make_client):
    with patch("routers.cleanup.emit_safe", new_callable=AsyncMock) as emit:
        async with make_client(user_id=2) as ac:
            url = f"/api/cleanup/galleries/{MINE}"
            await ac.post(f"{url}/decide", json={"keep_ids": [102]})
            await ac.post(f"{url}/undo", json={"unkeep_ids": [102]})
            assert emit.await_count == 0
            await ac.post(f"{url}/decide", json={"hide_ids": [101]})
            await ac.post(f"{url}/undo", json={"restore_ids": [101]})
    assert [(c.args[0], c.kwargs["resource_id"]) for c in emit.await_args_list] == [("gallery.updated", MINE)] * 2


_NOW = "2100-01-01T00:00:00+00:00"


async def _hide_all(ac, gid=MINE, **body):
    return await ac.post(
        f"/api/cleanup/galleries/{gid}/hide-suggested", json={"min_score": 0.9, "suggested_before": _NOW, **body}
    )


async def test_hide_all_hides_shown_level_only_and_undo_proposes_again(suggested, make_client, ext_client):
    headers = await _token(suggested)

    async def decisions():
        body = (await ext_client.get(f"{_BASE}/suggestions/images?limit=3", headers=headers)).json()
        return [i["decision"] for i in body["items"]]

    async with make_client(user_id=2) as ac:
        assert (await _hide_all(ac, suggested_before="2000-01-01T00:00:00Z")).json() == {"hidden_ids": []}
        assert (await _hide_all(ac, except_ids=[102])).json() == {"hidden_ids": [101]}
        assert (await _hide_all(ac)).json() == {"hidden_ids": [102]}
        assert (await _hide_all(ac)).json() == {"hidden_ids": []}
        assert await decisions() == ["bulk_hidden", "bulk_hidden", "undecided"]
        # A provider that scored the image before the hide cannot remove the mark.
        await _post(ext_client, headers, (101, None))
        assert (await decisions())[0] == "bulk_hidden"
        await ac.post(f"/api/cleanup/galleries/{MINE}/undo", json={"restore_ids": [101, 102]})
        assert await decisions() == ["undecided"] * 3
        assert (await ac.get(f"/api/cleanup/galleries/{MINE}/image-ids")).json() == {"image_ids": [101, 102]}
    assert await _rows(suggested, "SELECT * FROM image_keeps") == []


@pytest.mark.parametrize("batch", [False, True])
async def test_image_restored_from_the_gallery_after_hide_all_is_not_hidden_again(suggested, make_client, batch):
    async with make_client(user_id=2) as ac:
        await _hide_all(ac)
        if batch:
            url, body = "/api/library/galleries/instagram/g10/images/restore-batch", {"image_ids": [102]}
        else:
            url, body = "/api/library/images/102/restore", None
        assert (await ac.post(url, json=body)).status_code == 200
        assert (await _hide_all(ac)).json() == {"hidden_ids": []}
    assert await _rows(suggested, "SELECT image_id, user_id FROM image_keeps") == [(102, 2)]


async def test_restoring_a_reviewed_hide_from_the_gallery_records_no_keep(suggested, make_client):
    async with make_client(user_id=2) as ac:
        await ac.post(f"/api/cleanup/galleries/{MINE}/decide", json={"hide_ids": [101]})
        await ac.post("/api/library/images/101/restore")
    assert await _rows(suggested, "SELECT * FROM image_keeps") == []


async def test_hide_all_refuses_galleries_the_user_may_not_edit(suggested, make_client):
    async with make_client(user_id=2) as ac:
        statuses = {gid: (await _hide_all(ac, gid)).status_code for gid in HIDDEN_FROM_MEMBER}
        assert (await _hide_all(ac, suggested_before="2026-01-01T00:00:00")).status_code == 422
    assert statuses == {PRIVATE: 404, READONLY: 403, TRASHED: 404}
    async with make_client(user_id=4, role="viewer") as ac:
        assert (await _hide_all(ac)).status_code == 403
    assert await _rows(suggested, "SELECT count(*) FROM images WHERE visibility <> 'active'") == [(0,)]


async def test_kept_image_is_proposed_again_only_after_its_content_changes(suggested, make_client):
    async def proposed(ac):
        body = (await ac.get(f"/api/cleanup/galleries/{MINE}/images?min_score=0.5")).json()
        return [i["image_id"] for i in body["items"]]

    async with make_client(user_id=2) as ac:
        await ac.post(f"/api/cleanup/galleries/{MINE}/decide", json={"keep_ids": [102]})
        assert await proposed(ac) == [101, 103]
        new_sha = _sha(555)
        await _exec(suggested, "INSERT INTO blobs (sha256, file_size, extension) VALUES (:s, 1, '.jpg')", s=new_sha)
        await _exec(suggested, "UPDATE images SET blob_sha256 = :s WHERE id = 102", s=new_sha)
        await suggested.commit()
        assert await proposed(ac) == [101, 103]  # the old suggestion no longer matches
        await _exec(suggested, "UPDATE hide_suggestions SET blob_sha256 = :s WHERE image_id = 102", s=new_sha)
        await suggested.commit()
        assert await proposed(ac) == [102, 101, 103]


async def test_excluded_blob_is_not_proposed(suggested, make_client):
    await _exec(
        suggested,
        "INSERT INTO excluded_blobs (gallery_id, blob_sha256) VALUES (:g, :s)",
        g=MINE,
        s=_sha(102),
    )
    await suggested.commit()
    async with make_client(user_id=2) as ac:
        assert (await ac.get("/api/cleanup/summary")).json()["suggested_images"] == 2


@pytest.mark.parametrize(("gid", "status"), [(PRIVATE, 404), (READONLY, 403), (TRASHED, 404)])
async def test_decide_and_undo_cannot_change_an_uneditable_gallery(suggested, make_client, gid, status):
    before = await _rows(suggested, "SELECT * FROM images ORDER BY id")
    async with make_client(user_id=2) as ac:
        decide = await ac.post(
            f"/api/cleanup/galleries/{gid}/decide", json={"hide_ids": [gid * 10 + 1], "keep_ids": [gid * 10 + 2]}
        )
        undo = await ac.post(f"/api/cleanup/galleries/{gid}/undo", json={"unkeep_ids": [gid * 10 + 2]})
    assert (decide.status_code, undo.status_code) == (status, status)
    assert await _rows(suggested, "SELECT * FROM images ORDER BY id") == before
    assert await _rows(suggested, "SELECT * FROM image_keeps") == []


async def test_decide_skips_foreign_ids_and_undo_restores_order(suggested, make_client):
    order = f"SELECT id, page_num, visibility FROM images WHERE gallery_id = {MINE} ORDER BY id"
    before = await _rows(suggested, order)
    async with make_client(user_id=2) as ac:
        decided = await ac.post(
            f"/api/cleanup/galleries/{MINE}/decide", json={"hide_ids": [103, 101, 111], "keep_ids": [102, 112]}
        )
        assert decided.json() == {"hidden_ids": [101, 103], "kept_ids": [102], "remaining_pages": 1}
        assert await _rows(suggested, order) == [
            (101, -101, "user_hidden"),
            (102, 1, "active"),
            (103, -103, "user_hidden"),
        ]
        again = await ac.post(f"/api/cleanup/galleries/{MINE}/decide", json={"hide_ids": [101]})
        assert again.json() == {"hidden_ids": [], "kept_ids": [], "remaining_pages": 1}
        undone = await ac.post(
            f"/api/cleanup/galleries/{MINE}/undo", json={"restore_ids": [103, 101, 111], "unkeep_ids": [102, 112]}
        )
    assert undone.json() == {"restored": 2, "unkept": 1, "remaining_pages": 3}
    assert await _rows(suggested, order) == before
    assert await _rows(suggested, "SELECT * FROM image_keeps") == []


@pytest.mark.parametrize("body", [{}, {"hide_ids": [101], "keep_ids": [101]}, {"hide_ids": list(range(1001))}])
async def test_decide_rejects_empty_overlapping_or_oversized_bodies(suggested, make_client, body):
    async with make_client(user_id=2) as ac:
        assert (await ac.post(f"/api/cleanup/galleries/{MINE}/decide", json=body)).status_code == 422


@pytest.mark.parametrize(
    "path", ["/summary", "/galleries", f"/galleries/{MINE}/images", f"/galleries/{MINE}/image-ids", "/hidden"]
)  # POSTs share the same dependency
async def test_viewer_cannot_use_the_cleanup_api(data, make_client, path):
    async with make_client(user_id=4, role="viewer") as ac:
        assert (await ac.get(f"/api/cleanup{path}")).status_code == 403


async def test_hidden_lists_purgeable_bytes_per_editable_gallery(data, make_client):
    old = "2026-01-01 00:00:00.000000"
    for gid in (MINE, *HIDDEN_FROM_MEMBER, SHARED):
        await _image(data, gid * 10 + 4, gid, 4, hidden_at=old, size=100)
    await _image(data, 105, MINE, 5, hidden_at=old, size=50)
    # Shared with an active image elsewhere: purging frees nothing.
    await _image(data, 106, MINE, 6, sha=_sha(111), hidden_at=old)
    # Hidden in two editable galleries: only purging both frees it.
    await _image(data, 107, MINE, 7, sha=_sha(777), hidden_at=old, size=1000)
    await _image(data, 147, SHARED, 7, sha=_sha(777), hidden_at=old)
    # A linked file is never purged, so it is not counted.
    await _exec(data, "INSERT INTO blob_locations (blob_sha256, external_path) VALUES (:s, '/x')", s=_sha(101))
    await _image(data, 108, MINE, 8, sha=_sha(101), hidden_at=old, external_path="/x")
    await data.commit()
    async with make_client(user_id=2) as ac:
        hidden = (await ac.get("/api/cleanup/hidden")).json()
        past_end = (await ac.get("/api/cleanup/hidden?offset=10")).json()
        summary = (await ac.get("/api/cleanup/summary")).json()
    assert [(g["gallery_id"], g["count"], g["reclaimable_bytes"]) for g in hidden["items"]] == [
        (MINE, 4, 150),
        (SHARED, 2, 100),
    ]
    assert (hidden["total"], past_end["total"], past_end["items"]) == (2, 2, [])
    assert (summary["hidden_images"], summary["hidden_reclaimable_bytes"]) == (6, 1250)


# ── Purge with hidden_before ──────────────────────────────────────────


@pytest.fixture
def _no_purge_side_effects():
    with (
        patch("routers.explorer_galleries.invalidate_sources_cache", new_callable=AsyncMock),
        patch("routers.explorer_galleries.emit_safe", new_callable=AsyncMock),
    ):
        yield


@pytest.mark.parametrize("target", [{"all_hidden": True}, {"image_ids": [104, 105, 106]}])
async def test_purge_hidden_before_spares_later_hides_in_preview_and_delete(
    data, make_client, _no_purge_side_effects, target
):
    await _image(data, 104, MINE, 4, hidden_at="2026-01-01 00:00:00.000000", size=10)
    await _image(data, 105, MINE, 5, hidden=True, size=20)  # no hidden_at: counts as earlier
    await _image(data, 106, MINE, 6, hidden_at="2026-03-01 00:00:00.000000", size=40)
    await data.commit()
    url = f"/api/explorer/galleries/{MINE}/images/purge"
    # 2026-02-01T00:00Z written with an offset: the filter compares instants.
    body = {**target, "hidden_before": "2026-02-01T08:00:00+08:00"}
    async with make_client(user_id=2) as ac:
        preview = (await ac.post(url, json={**body, "dry_run": True})).json()
        result = (await ac.post(url, json=body)).json()
        naive = await ac.post(url, json={**target, "hidden_before": "2026-02-01T00:00:00"})
    assert (preview["purgeable"], preview["reclaim_bytes"]) == (2, 30)
    assert (result["purged"], result["reclaim_bytes"]) == (2, 30)
    assert naive.status_code == 422
    assert await _rows(data, "SELECT id FROM images WHERE visibility = 'user_hidden'") == [(106,)]
