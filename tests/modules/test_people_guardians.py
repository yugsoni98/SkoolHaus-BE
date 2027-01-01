from datetime import date

from httpx import AsyncClient

from tests.academic_helpers import make_year
from tests.access_helpers import make_member
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P, add_student, school_year

A = "/api/v1/academic"


async def test_guardians_siblings_and_restrictions(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    kid = await add_student(
        client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Ira", "Jain", gender="female"
    )
    mother_phone = random_phone()
    r = await client.post(
        f"{P}/students/{kid['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {
                "first_name": "Neha",
                "last_name": "Jain",
                "phones": [mother_phone],
                "income_band": "3l_5l",
            },
        },
    )
    assert r.status_code == 201, r.text
    mother = r.json()["items"][0]
    assert mother["is_primary"] is True
    assert mother["gets_fee_messages"] is True
    assert mother["income_band"] == "3l_5l"

    # A sibling at the Ajmer branch: front desk there finds the mother by phone.
    sib = await add_student(client, owner, setup.ajmer, None, "Dev", "Jain")
    ajmer_desk = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        )
    )
    found = (
        await client.get(f"{P}/guardians", headers=ajmer_desk, params={"phone": mother_phone[-10:]})
    ).json()["items"]
    assert found == [
        {
            "id": mother["id"],
            "first_name": "Neha",
            "last_name": "Jain",
            "children": 1,
            "elsewhere": True,
        }
    ]
    r = await client.post(
        f"{P}/students/{sib['id']}/guardians",
        headers=ajmer_desk,
        json={"relation": "mother", "guardian_id": mother["id"]},
    )
    assert r.status_code == 201
    sibs = (await client.get(f"{P}/students/{sib['id']}/siblings", headers=owner)).json()
    assert [s["id"] for s in sibs["items"]] == [kid["id"]]
    ajmer_view = (await client.get(f"{P}/students/{sib['id']}/siblings", headers=ajmer_desk)).json()
    assert ajmer_view == {"items": [], "others": 1}

    father = await client.post(
        f"{P}/students/{kid['id']}/guardians",
        headers=owner,
        json={
            "relation": "father",
            "restriction": "Court order: no contact or collection",
            "guardian": {"first_name": "Rohit", "phones": [random_phone()]},
        },
    )
    row = next(g for g in father.json()["items"] if g["relation"] == "father")
    assert row["can_collect"] is False
    assert row["restriction"].startswith("Court order")
    desk = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "front_desk", "schools", [setup.jaipur])
        )
    )
    seen = (await client.get(f"{P}/students/{kid['id']}/guardians", headers=desk)).json()
    f = next(g for g in seen["items"] if g["relation"] == "father")
    assert f["restricted"] is True
    assert f["can_collect"] is False
    assert "restriction" not in f
    assert "income_band" not in f
    # Moving primary keeps exactly one.
    await client.patch(
        f"{P}/students/{kid['id']}/guardians/{row['id']}", headers=owner, json={"is_primary": True}
    )
    now = (await client.get(f"{P}/students/{kid['id']}/guardians", headers=owner)).json()
    assert [g["relation"] for g in now["items"] if g["is_primary"]] == ["father"]


async def test_guardian_account_sees_only_own_children(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client)
    kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Ira")
    other = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Om")
    r = await client.post(
        f"{P}/students/{kid['id']}/guardians",
        headers=owner,
        json={"relation": "mother", "guardian": {"first_name": "Neha", "phones": [random_phone()]}},
    )
    gid = r.json()["items"][0]["id"]
    inv = await client.post(f"{P}/guardians/{gid}/invite", headers=owner)
    assert inv.status_code == 200, inv.text
    h = bearer(await token_for(setup.org_id, __import__("uuid").UUID(inv.json()["account_id"])))
    mine = (await client.get("/api/v1/me/children", headers=h)).json()["items"]
    assert [(c["id"], c["relation"], c["section"]["en"]) for c in mine] == [
        (kid["id"], "mother", "Class 6 A")
    ]
    assert (await client.get(f"{P}/students/{kid['id']}", headers=h)).status_code == 200
    assert (await client.get(f"{P}/students/{other['id']}", headers=h)).status_code == 404
    listed = (await client.get(f"{P}/students", headers=h)).json()["items"]
    assert [s["id"] for s in listed] == [kid["id"]]
    # The calendar opens for the child's school only.
    assert (
        await client.get(f"{A}/calendar/entries", headers=h, params={"year_id": year["id"]})
    ).status_code == 200
    ajmer_year = await make_year(client, owner, setup.ajmer, start=date(2026, 6, 15), board="state")
    assert (
        await client.get(f"{A}/calendar/entries", headers=h, params={"year_id": ajmer_year["id"]})
    ).status_code == 404


async def test_teacher_who_is_also_a_parent_keeps_one_account(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    teacher = await make_member(setup, "class_teacher", "sections")
    from tests.access_helpers import get_account

    acct = await get_account(setup, teacher)
    from sqlalchemy import select

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.identity.models import LoginIdentity

    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        phone = (
            await db.execute(
                select(LoginIdentity.identifier).where(LoginIdentity.account_id == acct.id)
            )
        ).scalar_one()
    kid = await add_student(client, owner, setup.jaipur, secs["Class 7 B"]["id"], "Tara")
    r = await client.post(
        f"{P}/students/{kid['id']}/guardians",
        headers=owner,
        json={"relation": "mother", "guardian": {"first_name": "Member", "phones": [phone]}},
    )
    inv = await client.post(f"{P}/guardians/{r.json()['items'][0]['id']}/invite", headers=owner)
    assert inv.json()["account_id"] == str(teacher)
    h = bearer(await token_for(setup.org_id, teacher))
    mine = (await client.get("/api/v1/me/children", headers=h)).json()["items"]
    assert [c["id"] for c in mine] == [kid["id"]]


async def test_restricted_guardian_loses_the_child_in_the_portal(client: AsyncClient) -> None:
    import uuid
    from types import SimpleNamespace

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.comms.notices import audience
    from tests.access_helpers import switch_on

    setup, owner, _, secs = await school_year(client)
    await switch_on(setup.org_id, setup.jaipur, "fees", "attendance")
    kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Ira")
    r = await client.post(
        f"{P}/students/{kid['id']}/guardians",
        headers=owner,
        json={
            "relation": "father",
            "guardian": {"first_name": "Rohit", "phones": [random_phone()]},
        },
    )
    link = r.json()["items"][0]
    inv = await client.post(f"{P}/guardians/{link['id']}/invite", headers=owner)
    account_id = uuid.UUID(inv.json()["account_id"])
    h = bearer(await token_for(setup.org_id, account_id))
    assert (await client.get("/api/v1/me/children", headers=h)).json()["items"]
    assert (await client.get("/api/v1/me/fees", headers=h)).json()["items"]
    assert (await client.get("/api/v1/me/attendance", headers=h)).json()["items"]
    assert (await client.get("/api/v1/me/privacy", headers=h)).json()["children"]
    assert "family" in (await client.get("/api/v1/me/home", headers=h)).json()
    r = await client.patch(
        f"{P}/students/{kid['id']}/guardians/{link['id']}",
        headers=owner,
        json={"restriction": "Court order: no access to school records"},
    )
    assert r.status_code == 200, r.text
    assert (await client.get("/api/v1/me/children", headers=h)).json()["items"] == []
    assert (await client.get(f"{P}/students/{kid['id']}", headers=h)).status_code == 404
    assert (await client.get("/api/v1/me/fees", headers=h)).json()["items"] == []
    assert (await client.get("/api/v1/me/attendance", headers=h)).json()["items"] == []
    assert (await client.get("/api/v1/me/privacy", headers=h)).json()["children"] == []
    assert "family" not in (await client.get("/api/v1/me/home", headers=h)).json()
    consent = await client.post(
        "/api/v1/me/consents",
        headers=h,
        json={"student_id": kid["id"], "purpose": "marketing", "given": True},
    )
    assert consent.status_code == 404
    ask = await client.post(
        "/api/v1/me/data-requests", headers=h, json={"student_id": kid["id"], "kind": "copy"}
    )
    assert ask.status_code == 404
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        school_notice = SimpleNamespace(audience="school", school_id=setup.jaipur)
        reached = await audience(db, school_notice)  # type: ignore[arg-type]
    assert account_id not in {a for a, _ in reached}
    # Staff still see the restriction.
    seen = (await client.get(f"{P}/students/{kid['id']}/guardians", headers=owner)).json()
    assert seen["items"][0]["restriction"].startswith("Court order")
