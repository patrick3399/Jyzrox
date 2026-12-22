"""Outermost request middleware: request id, Server-Timing, HTTP record (ADR 0031)."""

from fastapi import APIRouter, Depends, FastAPI, Request
from httpx import ASGITransport, AsyncClient

from core.request_context import current_request_id
from core.request_middleware import HttpRecord, RequestContextMiddleware


def _app(observers):
    app = FastAPI()

    async def auth(request: Request) -> dict:
        request.state.auth_user_id = 7
        return {"user_id": 7}

    @app.delete("/api/things/{thing_id}")
    async def delete_thing(thing_id: int, _: dict = Depends(auth)):
        return {"rid": current_request_id()}

    @app.get("/api/open")
    async def open_endpoint():
        return {}

    # Nested include_router with prefixes: the leaf route only knows "/{item_id}".
    inner = APIRouter()

    @inner.delete("/{item_id}")
    async def delete_item(item_id: int, _: dict = Depends(auth)):
        return {}

    outer = APIRouter()
    outer.include_router(inner, prefix="/items")
    app.include_router(outer, prefix="/api/shelves/{shelf_id}")

    app.add_middleware(RequestContextMiddleware, observers=observers)
    return app


def _client(observers):
    return AsyncClient(transport=ASGITransport(app=_app(observers)), base_url="http://t")


async def test_request_middleware_reports_route_template_user_status_and_timing_headers():
    records: list[HttpRecord] = []
    async with _client([records.append]) as c:
        resp = await c.delete("/api/things/42")

    assert resp.status_code == 200
    (rec,) = records
    assert (rec.method, rec.route, rec.path, rec.status, rec.user_id) == (
        "DELETE",
        "/api/things/{thing_id}",
        "/api/things/42",
        200,
        7,
    )
    assert resp.headers["x-request-id"] == rec.request_id == resp.json()["rid"]
    assert len(rec.request_id) == 16
    assert resp.headers["server-timing"].startswith("app;dur=")


async def test_request_middleware_reports_the_full_template_through_nested_routers():
    """Tripwire for FastAPI upgrades: the prefixed template comes from a FastAPI-internal scope key."""
    records: list[HttpRecord] = []
    async with _client([records.append]) as c:
        await c.delete("/api/shelves/3/items/9")

    assert records[0].route == "/api/shelves/{shelf_id}/items/{item_id}"


async def test_request_middleware_survives_a_failing_observer_and_anonymous_requests():
    def boom(_record):
        raise RuntimeError("observer bug")

    records: list[HttpRecord] = []
    async with _client([boom, records.append]) as c:
        resp = await c.get("/api/open")

    assert resp.status_code == 200
    assert records[0].user_id is None
    assert current_request_id() is None, "request id must not leak out of the request"
