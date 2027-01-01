"""CI guards: every table with an org_id has forced row-level security, and every route
declares who may call it. A new table or route that forgets either fails here."""

import re
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.http.guards import PUBLIC, _guarded

# Tables with an org_id that are not tenant data, and why. Each is read only by platform
# code that never takes a tenant from a request.
NOT_TENANT_TABLES = {
    "outbox_event": "the event queue; the worker reads every tenant's events",
    "dead_letter": "failed jobs, read only by the SkoolHaus team",
    "tenant_route": "finds the organisation for a sign-in before any tenant is known",
    "device_route": "finds the organisation for a punch machine before any tenant is known",
    "platform_tenant": "the SkoolHaus team's directory of organisations",
    "platform_ops_event": "the SkoolHaus team's own activity log",
}

# Routes outside /api/v1 that anyone may call, and why.
OPEN_OUTSIDE_API = {
    "/health/live": "load balancer liveness",
    "/health/ready": "load balancer readiness",
    "/metrics": "checks METRICS_TOKEN or METRICS_ALLOW_IPS itself on a live system",
    "/docs": "developers only; off on staging and production",
    "/docs/oauth2-redirect": "part of /docs",
    "/openapi.json": "developers only; off on staging and production",
}


async def test_every_org_table_has_forced_row_level_security(conn: AsyncConnection) -> None:
    rows = (
        await conn.execute(
            text("""
        SELECT c.relname, c.relforcerowsecurity, c.relispartition,
               EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid) AS has_policy,
               has_table_privilege(current_user, c.oid, 'SELECT') AS app_can_read
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'org_id' AND NOT a.attisdropped
        WHERE c.relkind IN ('r', 'p')
    """)
        )
    ).all()
    assert len(rows) > 50
    missing = []
    for name, forced, partition, has_policy, app_can_read in rows:
        if name in NOT_TENANT_TABLES:
            continue
        if partition and not app_can_read:
            # Read through its parent, which carries the policy; the app role can't
            # read the partition on its own.
            continue
        if not (forced and has_policy):
            missing.append(name)
    assert missing == [], f"tables with org_id but no forced row-level security: {missing}"


TEST_ONLY = ("/_t/", "/test-only/")


def _routes(app: FastAPI) -> list[tuple[str, str, object]]:
    out = []
    for route in iter_route_contexts(app.routes):
        if not isinstance(route.original_route, APIRoute):
            continue
        for method in sorted(route.methods or []):
            out.append((method, route.path or "", getattr(route, "dependant", None)))
    return out


def test_every_route_has_a_guard_or_is_listed_as_open(app: FastAPI) -> None:
    routes = _routes(app)
    assert len(routes) > 300
    bad = []
    for method, path, dependant in routes:
        if path.startswith(TEST_ONLY):
            continue  # routes other tests add to the shared app
        if path.startswith("/api/v1/"):
            if path in PUBLIC or _guarded(dependant):
                continue
        elif path in OPEN_OUTSIDE_API:
            continue
        bad.append(f"{method} {path}")
    assert bad == [], f"routes with no permission rule: {bad}"
    # The open lists hold no route that no longer exists.
    paths = {p for _m, p, _d in routes}
    assert set(PUBLIC) <= paths
    assert {p for p in OPEN_OUTSIDE_API if not p.startswith("/docs")} - {"/openapi.json"} <= paths


def _fill(path: str) -> str:
    return re.sub(r"\{[^}]+\}", lambda _m: str(uuid.uuid4()), path)


@pytest.fixture
async def anonymous(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_every_guarded_route_refuses_without_sign_in(
    app: FastAPI, anonymous: httpx.AsyncClient
) -> None:
    """The permission matrix's first row: no token, no answer, on every guarded route."""
    wrong = []
    async with anonymous as c:
        for method, path, _d in _routes(app):
            if not path.startswith("/api/v1/") or path in PUBLIC:
                continue
            r = await c.request(method, _fill(path), json={})
            if r.status_code != 401:
                wrong.append(f"{method} {path} -> {r.status_code}")
    assert wrong == [], wrong
