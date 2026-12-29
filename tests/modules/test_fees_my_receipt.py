import uuid

from httpx import AsyncClient

from tests.fees_helpers import F, fee_school, kid, staff
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P


async def test_parent_downloads_only_their_own_receipts(client: AsyncClient) -> None:
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    b = await kid(client, owner, setup, secs["Class 2 A"]["id"], "Bela")
    mother = await client.post(
        f"{P}/students/{a['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [random_phone()]},
        },
    )
    gid = mother.json()["items"][0]["id"]
    inv = await client.post(f"{P}/guardians/{gid}/invite", headers=owner)
    parent = bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    desk = await staff(setup, "front_desk")
    own = await client.post(
        f"{F}/payments",
        headers=desk,
        json={"student_id": a["id"], "amount": 500, "method": "cash"},
    )
    other = await client.post(
        f"{F}/payments",
        headers=desk,
        json={"student_id": b["id"], "amount": 500, "method": "cash"},
    )
    assert own.status_code == 201
    assert other.status_code == 201

    r = await client.get(f"/api/v1/me/fees/payments/{own.json()['id']}/receipt.pdf", headers=parent)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")

    r = await client.get(
        f"/api/v1/me/fees/payments/{other.json()['id']}/receipt.pdf", headers=parent
    )
    assert r.status_code == 404
    r = await client.get(f"/api/v1/me/fees/payments/{uuid.uuid4()}/receipt.pdf", headers=parent)
    assert r.status_code == 404
