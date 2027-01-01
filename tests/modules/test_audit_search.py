"""The audit screen's API: search, paging, names, CSV, school-scoped readers; and the
SkoolHaus team's read of security_log."""

import uuid

from httpx import AsyncClient
from sqlalchemy import text

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.modules.audit.writer import audit
from tests.access_helpers import make_member, make_org_setup
from tests.identity_helpers import bearer, token_for
from tests.modules.test_platform_ops import _login, _operator

EV = "/api/v1/audit/events"
MOBILE = {"X-SkoolHaus-Client": "mobile"}


async def _seed(org_id: uuid.UUID, school: uuid.UUID | None, action: str, target: str) -> None:
    with tenant_scope(TenantContext(org_id=org_id)):
        async with unit_of_work() as db:
            await apply_tenant(db, org_id)
            await audit(
                db,
                action,
                org_id=org_id,
                target_type="student",
                target_id=target,
                school_id=school,
                changes={"name": {"from": "Ira", "to": "Irra"}},
            )


async def test_search_filters_names_paging_and_csv(client: AsyncClient) -> None:
    setup = await make_org_setup()
    admin_id = await make_member(setup, "school_admin")
    admin = bearer(await token_for(setup.org_id, admin_id))
    await _seed(setup.org_id, setup.jaipur, "people.student.updated", "stu-jaipur-1")
    await _seed(setup.org_id, setup.ajmer, "people.student.updated", "stu-ajmer-1")
    await _seed(setup.org_id, setup.jaipur, "fees.head.changed", "head-1")
    await _seed(setup.org_id, None, "access.role.created", "role-1")

    r = await client.get(EV, headers=admin, params={"action_prefix": "people."})
    assert r.status_code == 200, r.text
    assert {i["target_id"] for i in r.json()["items"]} == {"stu-jaipur-1", "stu-ajmer-1"}
    r = await client.get(EV, headers=admin, params={"q": "AJMER"})
    assert [i["target_id"] for i in r.json()["items"]] == ["stu-ajmer-1"]
    r = await client.get(EV, headers=admin, params={"school_id": str(setup.jaipur)})
    assert {i["target_id"] for i in r.json()["items"]} == {"stu-jaipur-1", "head-1"}
    r = await client.get(EV, headers=admin, params={"q": "%"})  # % is a letter, not a wildcard
    assert r.json()["items"] == []

    # Names of who did it come with each row.
    r = await client.get(EV, headers=admin, params={"action": "audit.events.read"})
    mine = r.json()["items"][0]
    assert mine["actor_account_id"] == str(admin_id)
    assert mine["actor_name"]

    first = await client.get(EV, headers=admin, params={"limit": 1, "action_prefix": "people."})
    assert first.json()["next_cursor"]
    second = await client.get(
        EV,
        headers=admin,
        params={"limit": 1, "action_prefix": "people.", "cursor": first.json()["next_cursor"]},
    )
    assert first.json()["items"][-1]["seq"] > second.json()["items"][0]["seq"]

    csv = await client.get(f"{EV}/export", headers=admin, params={"action_prefix": "people."})
    assert csv.status_code == 200
    assert csv.headers["content-disposition"].startswith("attachment")
    body = csv.content.decode("utf-8-sig")
    assert body.splitlines()[0].startswith("When (UTC),Seq,Who")
    assert "stu-jaipur-1" in body
    assert "stu-ajmer-1" in body
    got = await client.get(EV, headers=admin, params={"action": "download.audit.events"})
    (row,) = got.json()["items"]
    assert row["changes"]["rows"] == 2
    again = await client.get(EV, headers=admin, params={"action": "api.download"})
    assert again.json()["items"] == []  # the export's own row, no second generic one


async def test_school_scoped_readers_see_only_their_schools(client: AsyncClient) -> None:
    setup = await make_org_setup()
    principal = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "principal", "schools", [setup.jaipur])
        )
    )
    await _seed(setup.org_id, setup.jaipur, "people.student.updated", "stu-j")
    await _seed(setup.org_id, setup.ajmer, "people.student.updated", "stu-a")
    await _seed(setup.org_id, None, "access.role.created", "role-x")
    r = await client.get(EV, headers=principal, params={"target_type": "student"})
    assert r.status_code == 200, r.text
    assert [i["target_id"] for i in r.json()["items"]] == ["stu-j"]
    r = await client.get(EV, headers=principal, params={"action": "access.role.created"})
    assert r.json()["items"] == []  # organisation-wide rows are for organisation readers
    r = await client.get(EV, headers=principal, params={"school_id": str(setup.ajmer)})
    assert r.status_code == 404
    csv = await client.get(f"{EV}/export", headers=principal)
    assert "stu-a" not in csv.content.decode("utf-8-sig")


async def test_team_reads_security_log_and_schools_cannot(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/login/password",
        headers=MOBILE,
        json={"identifier": "9000000777", "password": "whatever-it-is-1"},
    )
    email, secret = await _operator()
    ops = bearer(await _login(client, email, secret))
    r = await client.get(
        "/api/v1/platform-ops/security-log", headers=ops, params={"kind": "sign_in_failed"}
    )
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items
    assert {i["kind"] for i in items} == {"sign_in_failed"}
    assert "9000000777" not in r.text  # people only as keyed hashes
    r = await client.get("/api/v1/platform-ops/security-log", headers=ops, params={"limit": 1})
    nxt = r.json()["next_cursor"]
    assert nxt
    older = await client.get(
        "/api/v1/platform-ops/security-log", headers=ops, params={"limit": 1, "cursor": nxt}
    )
    assert older.json()["items"][0]["at"] <= r.json()["items"][0]["at"]
    bad = await client.get(
        "/api/v1/platform-ops/security-log", headers=ops, params={"cursor": "nope"}
    )
    assert bad.status_code == 422

    async with unit_of_work() as db:
        viewed = (
            await db.execute(
                text(
                    "SELECT count(*) FROM platform_ops_event "
                    "WHERE action = 'platform.security_log.viewed'"
                )
            )
        ).scalar_one()
    assert viewed >= 3

    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    r = await client.get("/api/v1/platform-ops/security-log", headers=owner)
    assert r.status_code == 401
