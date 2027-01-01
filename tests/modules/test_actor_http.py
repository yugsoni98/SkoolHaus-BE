import uuid
from typing import Annotated

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel

from app.core.http.errors import Forbidden
from app.core.http.guards import UnguardedRoute, check_routes
from app.core.http.sensitive import Sensitive, redact
from app.modules.access.actor import maker_checker, require
from tests.access_helpers import get_account, make_member, make_org_setup
from tests.identity_helpers import bearer, make_staff, random_phone, token_for


def test_startup_check_refuses_a_route_without_a_rule() -> None:
    app = FastAPI()
    r = APIRouter()

    @r.get("/open")
    async def open_route() -> dict[str, str]:
        return {}

    @r.get("/guarded", dependencies=[require("platform.school.read")])
    async def guarded() -> dict[str, str]:
        return {}

    app.include_router(r, prefix="/api/v1/demo")
    with pytest.raises(UnguardedRoute, match="/api/v1/demo/open"):
        check_routes(app)
    check_routes(app, extra_public=["/api/v1/demo/open"])


def test_real_app_has_no_unguarded_route(app: FastAPI) -> None:
    check_routes(app)
    assert any(r.path == "/api/v1/me" for r in iter_route_contexts(app.routes))


def test_no_response_model_exposes_secrets(app: FastAPI) -> None:
    # The TOTP setup answer must show its secret once, so the person can scan it.
    allowed = {("TotpSetupOut", "secret")}
    bad = []
    routes = list(iter_route_contexts(app.routes))
    assert len(routes) > 30
    for route in routes:
        model = getattr(route, "response_model", None)
        models = [model] if isinstance(model, type) and issubclass(model, BaseModel) else []
        for m in models:
            for name in m.model_fields:
                risky = any(w in name.lower() for w in ("password", "hash", "secret"))
                if risky and (m.__name__, name) not in allowed:
                    bad.append(f"{m.__name__}.{name}")
    assert bad == []


def test_sensitive_fields_are_dropped_unless_held() -> None:
    class StudentOut(BaseModel):
        name: str
        blood_group: Annotated[str | None, Sensitive("health", "people.student.read_health")]

    obj = StudentOut(name="Asha", blood_group="B+")
    reads: list[str] = []
    assert redact(obj, lambda c: False) == {"name": "Asha"}
    out = redact(
        obj,
        lambda c: c == "people.student.read_health",
        lambda field, meta: reads.append(f"{meta.tag}:{field}"),
    )
    assert out["blood_group"] == "B+"
    assert reads == ["health:blood_group"]


def test_maker_cannot_check() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    maker_checker(a, b)
    with pytest.raises(Forbidden):
        maker_checker(a, a)


async def test_me_permissions_and_modules(client: httpx.AsyncClient) -> None:
    setup = await make_org_setup()
    teacher = await make_member(setup, "class_teacher", "schools", [setup.jaipur])
    h = bearer(await token_for(setup.org_id, teacher))
    me = await client.get("/api/v1/me", headers=h)
    assert me.status_code == 200, me.text
    assert me.json()["account_id"] == str(teacher)
    perms = (await client.get("/api/v1/me/permissions", headers=h)).json()
    assert perms["roles"] == ["class_teacher"]
    assert perms["codes"]["platform.school.read"]["schools"] == [str(setup.jaipur)]
    assert (await client.get("/api/v1/me/modules", headers=h)).json() == {"items": []}
    ok = await client.get(
        "/api/v1/me/modules", headers=bearer(await token_for(setup.org_id, teacher), setup.jaipur)
    )
    assert ok.status_code == 200
    denied = await client.get(
        "/api/v1/me", headers=bearer(await token_for(setup.org_id, teacher), setup.ajmer)
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "access.school_denied"


async def test_setup_only_token_reaches_only_mfa_setup(client: httpx.AsyncClient) -> None:
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.identity.models import UserAccount
    from app.modules.identity.sessions import ClientInfo, start_session

    made = await make_staff()
    async with unit_of_work() as db:
        await apply_tenant(db, made.org_id)
        acct = await db.get(UserAccount, made.account_id)
        assert acct is not None
        acct.mfa_required = True
        token = (await start_session(db, acct, ClientInfo())).access_token
    h = bearer(token)
    r = await client.get("/api/v1/me", headers=h)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "auth.mfa_setup_required"
    # It reaches the setup, which then asks for a code to the account's own phone or email.
    r = await client.post("/api/v1/me/mfa/totp", headers=h)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "auth.mfa_setup_code_required"


async def test_access_endpoints_and_cross_org_role_ids(client: httpx.AsyncClient) -> None:
    a = await make_org_setup()
    b = await make_org_setup()
    admin = bearer(await token_for(a.org_id, await make_member(a, "school_admin")))
    roles = await client.get("/api/v1/access/roles", headers=admin)
    assert roles.status_code == 200
    assert {r["template_key"] for r in roles.json()} >= {"org_owner", "guardian"}
    made = await client.post(
        "/api/v1/access/roles",
        headers=admin,
        json={"name": {"en": "Helpdesk"}, "codes": ["identity.account.read"]},
    )
    assert made.status_code == 201, made.text
    role_id = made.json()["id"]
    # Another organisation's role id is invisible: row-level security makes it not found.
    other = await client.patch(
        f"/api/v1/access/roles/{b.roles['front_desk']}", headers=admin, json={"codes": []}
    )
    assert other.status_code == 404
    perms = await client.get("/api/v1/access/permissions", headers=admin)
    assert "access.role.manage" in {p["code"] for p in perms.json()}
    member = await make_member(a, "front_desk")
    given = await client.post(
        "/api/v1/access/assignments",
        headers=admin,
        json={"account_id": str(member), "role_id": role_id, "scope_type": "organisation"},
    )
    assert given.status_code == 201, given.text
    listed = await client.get(
        "/api/v1/access/assignments", headers=admin, params={"account_id": str(member)}
    )
    assert len(listed.json()) == 2
    gone = await client.delete(f"/api/v1/access/assignments/{given.json()['id']}", headers=admin)
    assert gone.status_code == 200
    assert (
        await client.delete(f"/api/v1/access/roles/{role_id}", headers=admin)
    ).status_code == 200

    teacher = bearer(await token_for(a.org_id, await make_member(a, "class_teacher")))
    r = await client.post(
        "/api/v1/access/roles", headers=teacher, json={"name": {"en": "X"}, "codes": []}
    )
    assert r.status_code == 403
    # The review's super-admin gap: no school user can hand out platform powers.
    r = await client.post(
        "/api/v1/access/roles",
        headers=admin,
        json={"name": {"en": "Root"}, "codes": ["platform_ops.impersonate"]},
    )
    assert r.status_code == 422


async def test_identity_accounts_invite_and_lock(client: httpx.AsyncClient) -> None:
    setup = await make_org_setup()
    teacher = bearer(await token_for(setup.org_id, await make_member(setup, "class_teacher")))
    r = await client.post(
        "/api/v1/identity/accounts",
        headers=teacher,
        json={"first_name": "New", "kind": "staff", "phone": random_phone()},
    )
    assert r.status_code == 403  # the review's /users/adduser gap

    jadmin_id = await make_member(setup, "school_admin", "schools", [setup.jaipur])
    jadmin = bearer(await token_for(setup.org_id, jadmin_id))
    r = await client.post(
        "/api/v1/identity/accounts",
        headers=jadmin,
        json={
            "first_name": "Ravi",
            "kind": "staff",
            "phone": random_phone(),
            "role_id": str(setup.roles["class_teacher"]),
            "scope_type": "schools",
            "school_ids": [str(setup.ajmer)],
        },
    )
    assert r.status_code == 403
    r = await client.post(
        "/api/v1/identity/accounts",
        headers=jadmin,
        json={
            "first_name": "Ravi",
            "kind": "staff",
            "phone": random_phone(),
            "role_id": str(setup.roles["class_teacher"]),
            "scope_type": "schools",
            "school_ids": [str(setup.jaipur)],
        },
    )
    assert r.status_code == 201, r.text
    ravi = r.json()["account"]
    assert ravi["status"] == "invited"
    listed = await client.get("/api/v1/identity/accounts", headers=jadmin)
    ids = {x["id"] for x in listed.json()}
    assert ravi["id"] in ids
    assert str(setup.owner_id) not in ids  # the owner has no Jaipur role

    lock = await client.patch(
        f"/api/v1/identity/accounts/{ravi['id']}", headers=jadmin, json={"action": "disable"}
    )
    assert lock.json()["status"] == "disabled"
    assert (await get_account(setup, uuid.UUID(ravi["id"]))).status == "disabled"
    self_lock = await client.patch(
        f"/api/v1/identity/accounts/{jadmin_id}", headers=jadmin, json={"action": "lock"}
    )
    assert self_lock.status_code == 409


async def test_locked_account_is_signed_out_at_once(client: httpx.AsyncClient) -> None:
    setup = await make_org_setup()
    admin = bearer(await token_for(setup.org_id, await make_member(setup, "school_admin")))
    victim = await make_member(setup, "front_desk")
    vh = bearer(await token_for(setup.org_id, victim))
    assert (await client.get("/api/v1/me", headers=vh)).status_code == 200
    await client.patch(
        f"/api/v1/identity/accounts/{victim}", headers=admin, json={"action": "lock"}
    )
    r = await client.get("/api/v1/me", headers=vh)
    assert r.status_code == 401
