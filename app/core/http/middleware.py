"""Request id, timing and security headers."""

import re
import time
from collections.abc import Awaitable, Callable

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Scope

from app.core.db.ids import uuid7
from app.core.http import metrics
from app.core.http.context import RequestMeta, set_request_meta
from app.core.logging import get_logger

log = get_logger("http")
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


def route_template(scope: Scope) -> str | None:
    """The matched route's full pattern (/api/v1/students/{student_id}), or None."""
    ctx = (scope.get("fastapi") or {}).get("effective_route_context")
    path = getattr(ctx, "path_format", None) or getattr(ctx, "path", None)
    if path:
        return str(path)
    route = scope.get("route")
    return getattr(route, "path_format", None) or getattr(route, "path", None)


class RequestContextMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, *, hsts: bool = False) -> None:
        super().__init__(app)
        self.hsts = hsts

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _VALID_REQUEST_ID.match(incoming) else str(uuid7())
        request.state.request_id = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        set_request_meta(
            RequestMeta(
                ip=request.client.host if request.client else None,
                user_agent=(request.headers.get("user-agent") or "")[:300] or None,
                request_id=request_id,
            )
        )
        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        route = route_template(request.scope)
        await metrics.observe(
            request.method, route or "unmatched", response.status_code, duration_ms / 1000
        )
        log.info(
            "request",
            method=request.method,
            route=route or request.url.path,
            status=response.status_code,
            duration_ms=duration_ms,
            org_id=getattr(request.state, "org_id", None),
        )
        response.headers["X-Request-Id"] = request_id
        response.headers["Server-Timing"] = f"app;dur={duration_ms}"
        is_docs = request.url.path in ("/docs", "/redoc", "/openapi.json")
        for k, v in SECURITY_HEADERS.items():
            if k == "Content-Security-Policy" and is_docs:
                continue
            response.headers.setdefault(k, v)
        if self.hsts:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        return response
