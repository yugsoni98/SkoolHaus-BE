"""Guardians are found by phone through guardian_phone, which a trigger keeps in step with
guardian.phones (the JSON list can't use its index under row-level security, so an import
got slower the more schools the server held: QA suite PPL-IMP-02)."""

from httpx import AsyncClient
from sqlalchemy import text

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from tests.identity_helpers import random_phone
from tests.people_helpers import P, add_student, school_year


async def test_a_guardian_is_found_by_each_number_and_not_by_an_old_one(
    client: AsyncClient,
) -> None:
    setup, owner, _year, secs = await school_year(client)
    kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Asha")
    first, second, third = random_phone(), random_phone(), random_phone()
    r = await client.post(
        f"{P}/students/{kid['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [first, second]},
        },
    )
    assert r.status_code in (200, 201), r.text
    gid = r.json()["items"][0]["id"]

    async def found(phone: str) -> list[str]:
        r = await client.get(f"{P}/guardians", headers=owner, params={"phone": phone})
        assert r.status_code == 200, r.text
        return [g["id"] for g in r.json()["items"]]

    assert await found(first) == [gid]
    assert await found(second) == [gid]
    r = await client.patch(f"{P}/guardians/{gid}", headers=owner, json={"phones": [third]})
    assert r.status_code == 200, r.text
    assert await found(first) == []
    assert await found(third) == [gid]


async def test_another_trusts_numbers_stay_out_of_sight(client: AsyncClient) -> None:
    ours, owner_a, _y, secs_a = await school_year(client)
    theirs, owner_b, _y2, secs_b = await school_year(client)
    phone = random_phone()
    for setup, owner, secs in ((ours, owner_a, secs_a), (theirs, owner_b, secs_b)):
        kid = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Asha")
        await client.post(
            f"{P}/students/{kid['id']}/guardians",
            headers=owner,
            json={"relation": "father", "guardian": {"first_name": "Ravi", "phones": [phone]}},
        )
    r = await client.get(f"{P}/guardians", headers=owner_a, params={"phone": phone})
    assert len(r.json()["items"]) == 1
    async with unit_of_work() as db:
        await apply_tenant(db, ours.org_id)
        n = (await db.execute(text("SELECT count(*) FROM guardian_phone"))).scalar_one()
        assert n >= 1
        other = (
            await db.execute(
                text("SELECT count(*) FROM guardian_phone WHERE org_id = :o"), {"o": theirs.org_id}
            )
        ).scalar_one()
        assert other == 0
