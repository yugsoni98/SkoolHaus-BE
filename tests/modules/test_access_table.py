"""Every role template against every B1 endpoint that needs a permission: allowed exactly
when the template holds every code the route requires. Generated from the routes and the
templates, so a new route or template change is covered without editing this file."""

import re
import uuid

from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import AsyncClient

from app.modules.access.templates import TEMPLATES, codes_for
from tests.access_helpers import make_member, make_org_setup
from tests.identity_helpers import bearer, token_for


def _required(dependant: object) -> tuple[str, ...]:
    codes: tuple[str, ...] = ()
    for dep in getattr(dependant, "dependencies", []):
        codes += getattr(dep.call, "__classhive_codes__", ()) + _required(dep)
    return codes


def permission_routes(app: FastAPI) -> list[tuple[str, str, tuple[str, ...]]]:
    out = []
    for r in iter_route_contexts(app.routes):
        path = r.path or ""
        codes = _required(getattr(r, "dependant", None))
        if path.startswith("/api/v1/") and codes:
            for method in sorted(r.methods or []):
                out.append((method, path, codes))
    return out


async def test_every_template_against_every_permission_route(
    app: FastAPI, client: AsyncClient
) -> None:
    routes = permission_routes(app)
    assert len(routes) >= 14
    setup = await make_org_setup()
    checked = 0
    for t in TEMPLATES:
        scope = "self" if t.key in ("guardian", "student") else "organisation"
        account = setup.owner_id if t.key == "org_owner" else await make_member(setup, t.key, scope)
        h = bearer(await token_for(setup.org_id, account))
        held = set(codes_for(t.key))
        for method, path, codes in routes:
            url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
            kwargs = {"json": {}} if method in ("POST", "PATCH") else {}
            r = await client.request(method, url, headers=h, **kwargs)
            allowed = set(codes) <= held
            denied = r.status_code == 403 and r.json()["error"]["code"] == "access.denied"
            assert denied != allowed, f"{t.key} {method} {path} -> {r.status_code} {r.text}"
            checked += 1
    assert checked == len(routes) * len(TEMPLATES)
