"""The SkoolHaus team's console: onboard, add schools, switch modules, pause, reopen and
offboard. Each action is in the team's log and in the organisation's own audit log."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.http.errors import Forbidden
from app.modules.identity.models import UserAccount
from tests.identity_helpers import bearer, random_phone, token_for
from tests.modules.test_platform_ops import _login, _operator

OPS = "/api/v1/platform-ops"


async def _ops(client: AsyncClient) -> dict[str, str]:
    email, secret = await _operator()
    return bearer(await _login(client, email, secret))


async def _onboard(client: AsyncClient, ops: dict[str, str], name: str = "Lotus Vidya Trust"):  # type: ignore[no-untyped-def]
    phone = random_phone()
    r = await client.post(
        f"{OPS}/organisations",
        headers=ops,
        json={
            "name": name,
            "schools": [{"name": "Lotus Vidya, Kota", "code": "k1"}],
            "owner": {"first_name": "Meera", "last_name": "Joshi", "phone": phone},
            "modules": ["fees", "attendance"],
        },
    )
    assert r.status_code == 201, r.text
    return r.json(), phone


async def test_school_tokens_never_reach_the_console(client: AsyncClient) -> None:
    from tests.access_helpers import make_org_setup

    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    for path in ("/organisations", "/events", "/me"):
        assert (await client.get(f"{OPS}{path}", headers=owner)).status_code == 401


async def test_onboarding_makes_the_org_schools_modules_and_invited_owner(
    client: AsyncClient,
) -> None:
    ops = await _ops(client)
    made, phone = await _onboard(client, ops)
    org_id = made["org_id"]
    listed = (await client.get(f"{OPS}/organisations", headers=ops, params={"q": "lotus"})).json()
    assert org_id in [t["org_id"] for t in listed["items"]]

    d = (await client.get(f"{OPS}/organisations/{org_id}", headers=ops)).json()
    assert d["status"] == "active"
    assert d["owner_contact"] == phone
    assert d["schools"][0]["code"] == "K1"
    assert d["schools"][0]["modules"] == ["attendance", "fees"]
    assert d["owners"][0]["status"] == "invited"

    # A second school turns it into a trust; a module goes off again
    r = await client.post(
        f"{OPS}/organisations/{org_id}/schools",
        headers=ops,
        json={"name": "Lotus Vidya, Bundi", "code": "B1", "modules": ["exams"]},
    )
    assert r.status_code == 201, r.text
    dup = await client.post(
        f"{OPS}/organisations/{org_id}/schools", headers=ops, json={"name": "Again", "code": "b1"}
    )
    assert dup.json()["error"]["code"] == "platform.school_code_taken"
    school = d["schools"][0]["id"]
    off = await client.put(
        f"{OPS}/organisations/{org_id}/schools/{school}/modules/fees",
        headers=ops,
        json={"enabled": False},
    )
    assert off.json()["enabled"] is False
    core = await client.put(
        f"{OPS}/organisations/{org_id}/schools/{school}/modules/people",
        headers=ops,
        json={"enabled": False},
    )
    assert core.json()["error"]["code"] == "module.core"
    d = (await client.get(f"{OPS}/organisations/{org_id}", headers=ops)).json()
    assert d["kind"] == "trust"
    assert len(d["schools"]) == 2
    kota = next(x for x in d["schools"] if x["code"] == "K1")
    assert kota["modules"] == ["attendance"]

    # Every action is in the team's log, and the changes are in the school's own audit log
    actions = [
        e["action"]
        for e in (await client.get(f"{OPS}/events", headers=ops, params={"org_id": org_id})).json()[
            "items"
        ]
    ]
    for a in (
        "platform.organisation.onboarded",
        "platform.school.created",
        "platform.module.disabled",
        "platform.organisation.viewed",
    ):
        assert a in actions
    import uuid

    async with unit_of_work() as db:
        await apply_tenant(db, uuid.UUID(org_id))
        logged = set(
            (
                await db.execute(
                    text("SELECT action FROM audit_event WHERE actor_kind = 'operator'")
                )
            ).scalars()
        )
    assert {"platform.organisation.onboarded", "platform.module.disabled"} <= logged
    assert "platform.organisation.viewed" not in logged


async def test_pause_signs_everyone_out_and_offboard_needs_the_name(client: AsyncClient) -> None:
    import uuid

    ops = await _ops(client)
    made, _phone = await _onboard(client, ops, "Banyan Public School")
    org = uuid.UUID(made["org_id"])
    async with unit_of_work() as db:
        await apply_tenant(db, org)
        owner = (await db.execute(select(UserAccount))).scalars().first()
        assert owner is not None
        owner.status = "active"
    token = await token_for(org, owner.id)
    h = bearer(token)
    assert (await client.get("/api/v1/me", headers=h)).status_code == 200

    early = await client.post(
        f"{OPS}/organisations/{org}/offboard",
        headers=ops,
        json={"reason": "Contract ended in March", "confirm_name": "Banyan Public School"},
    )
    assert early.json()["error"]["code"] == "ops.suspend_first"
    short = await client.post(
        f"{OPS}/organisations/{org}/suspend", headers=ops, json={"reason": "x"}
    )
    assert short.status_code == 422
    r = await client.post(
        f"{OPS}/organisations/{org}/suspend",
        headers=ops,
        json={"reason": "Fees to SkoolHaus unpaid since October"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "suspended"
    assert r.json()["signed_out"] >= 1
    assert (await client.get("/api/v1/me", headers=h)).status_code == 401
    # No new sign-in while paused
    async with unit_of_work() as db:
        from app.modules.identity.sessions import ClientInfo, start_session

        await apply_tenant(db, org)
        acct = await db.get(UserAccount, owner.id)
        assert acct is not None
        with pytest.raises(Forbidden) as refused:
            await start_session(db, acct, ClientInfo())
        assert refused.value.code == "auth.org_suspended"

    back = await client.post(
        f"{OPS}/organisations/{org}/reactivate",
        headers=ops,
        json={"reason": "Paid in full on Dec 30"},
    )
    assert back.json()["status"] == "active"
    await client.post(
        f"{OPS}/organisations/{org}/suspend",
        headers=ops,
        json={"reason": "Leaving SkoolHaus at term end"},
    )
    wrong = await client.post(
        f"{OPS}/organisations/{org}/offboard",
        headers=ops,
        json={"reason": "Leaving SkoolHaus at term end", "confirm_name": "Banyan"},
    )
    assert wrong.json()["error"]["code"] == "ops.confirm_name"
    done = await client.post(
        f"{OPS}/organisations/{org}/offboard",
        headers=ops,
        json={"reason": "Leaving SkoolHaus at term end", "confirm_name": "banyan public school"},
    )
    assert done.json()["status"] == "offboarded"
    again = await client.post(
        f"{OPS}/organisations/{org}/reactivate", headers=ops, json={"reason": "Changed their mind"}
    )
    assert again.json()["error"]["code"] == "ops.status_conflict"
