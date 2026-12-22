"""require_auth exposes the user id to the outermost middleware (ADR 0031)."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from starlette.requests import Request


def _request():
    scope = {"type": "http", "method": "DELETE", "path": "/api/x", "headers": [], "state": {}}
    return scope, Request(scope)


async def test_require_auth_sets_auth_user_id_on_request_state_without_extra_io():
    import core.auth as auth_mod

    scope, request = _request()
    redis = AsyncMock()
    redis.get = AsyncMock(return_value=auth_mod.sign_session(json.dumps({"role": "member"})).encode())
    with patch("core.auth.get_redis", return_value=redis):
        out = await auth_mod.require_auth(request, vault_session="5:token")

    assert out == {"user_id": 5, "role": "member"}
    assert scope["state"]["auth_user_id"] == 5
    # One session read and nothing else: the media hot path must not change.
    assert [c[0] for c in redis.method_calls] == ["get"]


async def test_require_auth_leaves_no_user_id_when_the_session_is_rejected():
    import core.auth as auth_mod

    scope, request = _request()
    redis = AsyncMock()
    redis.get = AsyncMock(return_value=b'{"role": "admin"}:forged')
    with patch("core.auth.get_redis", return_value=redis), pytest.raises(HTTPException) as exc:
        await auth_mod.require_auth(request, vault_session="5:token")

    assert exc.value.status_code == 401
    assert "auth_user_id" not in scope["state"]
