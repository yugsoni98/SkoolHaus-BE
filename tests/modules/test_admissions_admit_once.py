import asyncio

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from tests.admissions_helpers import AD, apply, open_cycle
from tests.people_helpers import P


async def _accepted(client: AsyncClient):  # type: ignore[no-untyped-def]
    setup, owner, _, secs, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 40}]
    )
    app = await apply(client, owner, cycle["id"])
    for to in ("verified", "offered", "accepted"):
        r = await client.post(
            f"{AD}/applications/{app['id']}/status", headers=owner, json={"to": to}
        )
        assert r.status_code == 200, r.text
    return setup, owner, secs, app


async def test_two_admits_at_once_make_one_student(client: AsyncClient) -> None:
    _setup, owner, secs, app = await _accepted(client)
    url = f"{AD}/applications/{app['id']}/enrol"
    body = {"section_id": secs["Class 1 A"]["id"]}
    first, second = await asyncio.gather(
        client.post(url, headers=owner, json=body), client.post(url, headers=owner, json=body)
    )
    codes = sorted([first.status_code, second.status_code])
    assert codes == [200, 409], (first.text, second.text)
    refused = first if first.status_code == 409 else second
    assert refused.json()["error"]["code"] == "admissions.already_enrolled"
    kids = (await client.get(f"{P}/students", headers=owner, params={"q": "anya"})).json()
    assert len(kids["items"]) == 1
    again = await client.post(url, headers=owner, json=body)
    assert again.json()["error"]["code"] == "admissions.already_enrolled"


async def test_the_database_refuses_a_second_student_for_one_application(
    client: AsyncClient,
) -> None:
    setup, owner, secs, app = await _accepted(client)
    other = await apply(client, owner, app["cycle_id"], first="Bina")
    done = await client.post(
        f"{AD}/applications/{app['id']}/enrol",
        headers=owner,
        json={"section_id": secs["Class 1 A"]["id"]},
    )
    sid = done.json()["student_id"]
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        with pytest.raises(IntegrityError, match="uq_application_student"):
            async with db.begin_nested():
                await db.execute(
                    text("UPDATE application SET student_id = :s WHERE id = :a"),
                    {"s": sid, "a": other["id"]},
                )
