"""Admin activity API (ADR 0031)."""

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import text


async def _seed(db_session):
    await db_session.execute(text("INSERT INTO users (id, username, password_hash) VALUES (1, 'alice', 'x')"))
    await db_session.execute(
        text("INSERT INTO galleries (id, source, source_id, title) VALUES (9, 'fanbox', '9', 'Summer set')")
    )
    rows = [
        (1, "http.delete", "http", "user", "route", "/api/library/galleries/{gallery_id}", None, "r1", "ok"),
        (1, "gallery.deleted", "event", "user", "gallery", "9", None, "r1", "ok"),
        (None, "trash.cleaned", "event", "system", "system", None, '{"deleted": 4}', "job-x", "ok"),
        (1, "http.patch", "http", "user", "route", "/api/settings/{key}", None, "r2", "failed"),
    ]
    for uid, action, kind, actor, rtype, rid_, details, req, outcome in rows:
        await db_session.execute(
            text(
                "INSERT INTO audit_logs (user_id, action, kind, actor_kind, resource_type, resource_id, details, "
                "request_id, outcome) VALUES (:u, :a, :k, :ak, :rt, :ri, :d, :rq, :o)"
            ),
            {
                "u": uid,
                "a": action,
                "k": kind,
                "ak": actor,
                "rt": rtype,
                "ri": rid_,
                "d": details,
                "rq": req,
                "o": outcome,
            },
        )
    await db_session.commit()


async def test_list_activity_newest_first_with_usernames_and_gallery_labels(client, db_session):
    await _seed(db_session)
    resp = await client.get("/api/activity/")
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert [i["action"] for i in items] == ["http.patch", "trash.cleaned", "gallery.deleted", "http.delete"]
    deleted = items[2]
    assert (deleted["username"], deleted["resource_label"], deleted["request_id"]) == ("alice", "Summer set", "r1")
    assert items[1]["details"] == {"deleted": 4}
    assert items[1]["actor_kind"] == "system"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("action=gallery.", ["gallery.deleted"]),
        ("kind=http&outcome=failed", ["http.patch"]),
        ("actor_kind=system", ["trash.cleaned"]),
        ("request_id=r1", ["gallery.deleted", "http.delete"]),
    ],
)
async def test_list_activity_filters(client, db_session, query, expected):
    await _seed(db_session)
    resp = await client.get(f"/api/activity/?{query}")
    assert [i["action"] for i in resp.json()["items"]] == expected


async def test_list_activity_paginates_with_before_id(client, db_session):
    await _seed(db_session)
    first = (await client.get("/api/activity/?limit=2")).json()
    assert len(first["items"]) == 2 and first["next_before_id"] == first["items"][-1]["id"]
    rest = (await client.get(f"/api/activity/?limit=2&before_id={first['next_before_id']}")).json()
    assert [i["action"] for i in rest["items"]] == ["gallery.deleted", "http.delete"]


async def test_activity_requires_admin(make_client):
    async with make_client(user_id=2, role="member") as ac:
        assert (await ac.get("/api/activity/")).status_code == 403


async def test_activity_retention_roundtrip(client):
    with (
        patch("routers.activity.get_int_setting", AsyncMock(return_value=90)),
        patch("routers.activity.set_string_setting", AsyncMock()) as setter,
    ):
        assert (await client.get("/api/activity/retention")).json() == {"days": 90}
        assert (await client.patch("/api/activity/retention", json={"days": 30})).status_code == 200
    setter.assert_awaited_once_with("setting:activity_retention_days", "30")
    assert (await client.patch("/api/activity/retention", json={"days": 1})).status_code == 422


async def test_activity_api_item_shape_is_the_published_contract(client, db_session):
    await _seed(db_session)
    body = (await client.get("/api/activity/?limit=1")).json()
    assert set(body) == {"items", "next_before_id"}
    assert set(body["items"][0]) == {
        "id",
        "created_at",
        "kind",
        "action",
        "user_id",
        "username",
        "actor_kind",
        "resource_type",
        "resource_id",
        "resource_label",
        "details",
        "ip",
        "request_id",
        "outcome",
    }


@pytest.mark.parametrize("path", ["/api/activity/retention"])
async def test_activity_retention_requires_admin(make_client, path):
    async with make_client(user_id=2, role="member") as ac:
        assert (await ac.get(path)).status_code == 403
