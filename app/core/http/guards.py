"""Startup check: every /api/v1 route must declare who may call it."""

from collections.abc import Iterable

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

PUBLIC = frozenset(
    {
        "/api/v1/auth/login/password",
        "/api/v1/auth/login/mfa",
        "/api/v1/auth/otp/request",
        "/api/v1/auth/otp/verify",
        "/api/v1/auth/select-org",
        "/api/v1/auth/invite/accept",
        "/api/v1/auth/password/reset/request",
        "/api/v1/auth/password/reset/confirm",
        "/api/v1/auth/refresh",
        "/api/v1/auth/logout",
        "/api/v1/auth/.well-known/jwks.json",
        "/api/v1/platform-ops/auth/login",
        "/api/v1/system/modules",
        "/api/v1/files/download",
        "/api/v1/public/admissions/{org_id}/{school_id}/cycles",
        "/api/v1/public/admissions/{org_id}/{school_id}/otp",
        "/api/v1/public/admissions/{org_id}/{school_id}/applications",
        "/api/v1/fees/webhooks/{provider}/{org_id}",
        "/api/v1/attendance/iclock/cdata",
        "/api/v1/comms/webhooks/whatsapp/{org_id}",
        "/api/v1/attendance/iclock/getrequest",
        "/api/v1/attendance/iclock/k/{key}/cdata",
        "/api/v1/attendance/iclock/k/{key}/getrequest",
    }
)
"""Routes anyone may call. Each one does its own checks (ticket, cookie, rate limit)."""


class UnguardedRoute(RuntimeError):
    pass


def _guarded(dependant: object) -> bool:
    for dep in getattr(dependant, "dependencies", []):
        if getattr(dep.call, "__skoolhaus_guard__", False) or _guarded(dep):
            return True
    return False


def unguarded_routes(app: FastAPI) -> list[str]:
    bad = []
    # FastAPI keeps included routers lazily; route contexts give the mounted path and the
    # dependencies of each route together with those of the routers around it.
    for route in iter_route_contexts(app.routes):
        path = route.path or ""
        if not isinstance(route.original_route, APIRoute) or not path.startswith("/api/v1/"):
            continue
        if path in PUBLIC:
            continue
        if not _guarded(getattr(route, "dependant", None)):
            bad.append(f"{','.join(sorted(route.methods or []))} {path}")
    return bad


def check_routes(app: FastAPI, extra_public: Iterable[str] = ()) -> None:
    bad = [r for r in unguarded_routes(app) if r.split(" ", 1)[1] not in set(extra_public)]
    if bad:
        raise UnguardedRoute("routes without a permission rule: " + "; ".join(bad))
