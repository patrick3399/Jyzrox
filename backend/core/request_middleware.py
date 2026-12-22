"""Outermost ASGI middleware: request id, Server-Timing, HTTP record (ADR 0031).

Pure ASGI (not BaseHTTPMiddleware) so it adds no extra task per request. It sits
outside CSRF and rate limiting, so rejected writes are observed too. Observers run
after the response is sent and must never raise into the request.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from core.request_context import new_request_id, request_id_var


@dataclass(frozen=True, slots=True)
class HttpRecord:
    request_id: str
    method: str
    path: str
    route: str | None
    status: int
    duration_ms: float
    user_id: int | None
    client_ip: str | None


HttpObserver = Callable[[HttpRecord], None]


def _route_template(scope: Scope) -> str | None:
    # scope["route"].path is only the leaf under include_router. The prefixed
    # template lives in a FastAPI-internal key; test_request_middleware is the
    # tripwire if an upgrade moves it.
    context = scope.get("fastapi", {}).get("effective_route_context")
    return getattr(context, "path", None) or getattr(scope.get("route"), "path", None)


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, observers: list[HttpObserver] | None = None) -> None:
        self.app = app
        self.observers = list(observers or [])

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        rid = new_request_id()
        token = request_id_var.set(rid)
        state = scope.setdefault("state", {})
        state["request_id"] = rid
        started = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                elapsed_ms = (time.perf_counter() - started) * 1000
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", rid.encode()))
                headers.append((b"server-timing", f"app;dur={elapsed_ms:.1f}".encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            request_id_var.reset(token)
            client = scope.get("client")
            record = HttpRecord(
                request_id=rid,
                method=scope["method"],
                path=scope["path"],
                route=_route_template(scope),
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                user_id=state.get("auth_user_id"),
                client_ip=client[0] if client else None,
            )
            for observe in self.observers:
                try:
                    observe(record)
                except Exception:
                    pass
