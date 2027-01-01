"""The same payment reaching SkoolHaus twice makes one receipt (QA suite LOAD-FEE-03)."""

import asyncio

from httpx import AsyncClient

from tests.fees_helpers import F, fee_school, kid, staff


async def _pupil(client: AsyncClient):  # type: ignore[no-untyped-def]
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    b = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Bela")
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    return setup, owner, a, b


async def _receipts(client: AsyncClient, h: dict[str, str], sid: str) -> list[dict]:  # type: ignore[type-arg]
    return (await client.get(f"{F}/students/{sid}/account", headers=h)).json()["payments"]


async def test_the_same_upi_payment_pressed_twice_at_once_makes_one_receipt(
    client: AsyncClient,
) -> None:
    setup, owner, a, _b = await _pupil(client)
    desk = await staff(setup, "front_desk")
    body = {"student_id": a["id"], "amount": 250_000, "method": "upi", "reference": "UTR99887766"}
    first, second = await asyncio.gather(
        client.post(f"{F}/payments", headers=desk, json=body),
        client.post(f"{F}/payments", headers=desk, json=body),
    )
    codes = sorted([first.status_code, second.status_code])
    assert codes == [201, 409], (first.text, second.text)
    refused = first if first.status_code == 409 else second
    assert refused.json()["error"]["code"] == "fees.duplicate_reference"
    assert len(await _receipts(client, owner, a["id"])) == 1
    # Written a little differently, it is still the same transaction.
    again = await client.post(
        f"{F}/payments", headers=desk, json={**body, "reference": " utr99887766 "}
    )
    assert again.status_code == 409, again.text


async def test_a_reference_is_free_again_once_its_receipt_is_cancelled_or_bounced(
    client: AsyncClient,
) -> None:
    _setup, owner, a, b = await _pupil(client)
    cheque = {"student_id": a["id"], "amount": 100_000, "method": "cheque", "reference": "000451"}
    r = await client.post(f"{F}/payments", headers=owner, json=cheque)
    assert r.status_code == 201, r.text
    # Another family's cheque can carry the same number: it's another bank account.
    other = await client.post(
        f"{F}/payments", headers=owner, json={**cheque, "student_id": b["id"]}
    )
    assert other.status_code == 201, other.text
    bounced = await client.post(f"{F}/payments/{r.json()['id']}/bounce", headers=owner)
    assert bounced.status_code == 200, bounced.text
    # Handed in again after bouncing: accepted.
    r = await client.post(f"{F}/payments", headers=owner, json=cheque)
    assert r.status_code == 201, r.text


async def test_an_idempotency_key_gives_the_first_receipt_back(client: AsyncClient) -> None:
    setup, owner, a, _b = await _pupil(client)
    desk = await staff(setup, "front_desk")
    h = {**desk, "Idempotency-Key": "pay-form-7f3a2c91"}
    body = {"student_id": a["id"], "amount": 50_000, "method": "cash"}
    first, second = await asyncio.gather(
        client.post(f"{F}/payments", headers=h, json=body),
        client.post(f"{F}/payments", headers=h, json=body),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 201], (first.text, second.text)
    assert first.json()["receipt_number"] == second.json()["receipt_number"]
    assert len(await _receipts(client, owner, a["id"])) == 1
    # The same key with another amount is a mix-up, not a repeat.
    r = await client.post(f"{F}/payments", headers=h, json={**body, "amount": 60_000})
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "request.idempotency_mismatch"
    # Without a key, two cash payments of the same amount are two payments.
    for _ in range(2):
        r = await client.post(f"{F}/payments", headers=desk, json=body)
        assert r.status_code == 201, r.text
    assert len(await _receipts(client, owner, a["id"])) == 3
