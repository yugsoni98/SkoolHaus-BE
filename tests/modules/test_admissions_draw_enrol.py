import pytest
from httpx import AsyncClient

from app.modules.admissions.draw import digest, order
from app.modules.identity.normalise import normalise_phone
from app.modules.identity.otp import fake_inbox
from tests.admissions_helpers import AD, apply, open_cycle
from tests.identity_helpers import random_phone
from tests.people_helpers import P

PDF = b"%PDF-1.7\n" + b"0" * 500


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


def test_draw_order_is_reproducible() -> None:
    ids = [f"id-{i}" for i in range(20)]
    assert order("seed-one", ids) == order("seed-one", list(reversed(ids)))
    assert order("seed-one", ids) != order("seed-two", ids)
    assert digest(order("s", ids)) == digest(order("s", ids))


async def test_rte_draw_offers_seats_and_can_be_checked(client: AsyncClient) -> None:
    _setup, owner, _, _, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 8}]
    )  # 2 RTE seats
    apps = [await apply(client, owner, cycle["id"], pool="rte", first=f"Kid{i}") for i in range(5)]
    for a in apps:
        await client.post(
            f"{AD}/applications/{a['id']}/status", headers=owner, json={"to": "verified"}
        )
    r = await client.post(
        f"{AD}/cycles/{cycle['id']}/draw",
        headers=owner,
        json={"grade_level": "1", "pool": "rte", "seed": "public-seed-2026"},
    )
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["result"] == order("public-seed-2026", sorted(a["id"] for a in apps))
    statuses = {
        a["id"]: (await client.get(f"{AD}/applications/{a['id']}", headers=owner)).json()["status"]
        for a in apps
    }
    assert [statuses[i] for i in d["result"]] == [
        "offered",
        "offered",
        "waitlisted",
        "waitlisted",
        "waitlisted",
    ]
    again = await client.post(
        f"{AD}/cycles/{cycle['id']}/draw", headers=owner, json={"grade_level": "1", "pool": "rte"}
    )
    assert again.json()["error"]["code"] in ("admissions.draw_done", "admissions.draw_empty")
    check = (await client.get(f"{AD}/draws/{d['id']}/verify", headers=owner)).json()
    assert check["matches"] is True
    assert check["seed"] == "public-seed-2026"


async def test_accepted_offer_becomes_a_student(client: AsyncClient) -> None:
    setup, owner, _, secs, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 40}]
    )
    sibling_phone = random_phone()
    older = await client.post(
        f"{P}/students",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "first_name": "Riya",
            "birth_date": "2016-03-03",
            "gender": "female",
        },
    )
    await client.post(
        f"{P}/students/{older.json()['id']}/guardians",
        headers=owner,
        json={"relation": "mother", "guardian": {"first_name": "Ritu", "phones": [sibling_phone]}},
    )
    r = await client.post(
        f"{AD}/applications",
        headers=owner,
        json={
            "cycle_id": cycle["id"],
            "grade_level": "1",
            "pool": "rte",
            "child": {
                "first_name": "Anya",
                "last_name": "Gupta",
                "birth_date": "2019-01-15",
                "gender": "female",
                "social_category": "obc",
                "previous_status": "anganwadi",
            },
            "guardians": [
                {"relation": "mother", "first_name": "Ritu", "phone": sibling_phone},
                {"relation": "father", "first_name": "Raj", "phone": random_phone()},
            ],
        },
    )
    app = r.json()
    up = await client.post(
        f"{P}/applications/{app['id']}/documents",
        headers=owner,
        params={"kind": "birth_certificate"},
        content=PDF,
    )
    assert up.status_code == 201, up.text
    for to in ("verified", "offered"):
        await client.post(f"{AD}/applications/{app['id']}/status", headers=owner, json={"to": to})
    early = await client.post(
        f"{AD}/applications/{app['id']}/enrol",
        headers=owner,
        json={"section_id": secs["Class 1 A"]["id"]},
    )
    assert early.json()["error"]["code"] == "admissions.not_accepted"
    await client.post(
        f"{AD}/applications/{app['id']}/status", headers=owner, json={"to": "accepted"}
    )
    wrong = await client.post(
        f"{AD}/applications/{app['id']}/enrol",
        headers=owner,
        json={"section_id": secs["Class 2 A"]["id"]},
    )
    assert wrong.json()["error"]["code"] == "admissions.wrong_class"
    done = await client.post(
        f"{AD}/applications/{app['id']}/enrol",
        headers=owner,
        json={"section_id": secs["Class 1 A"]["id"]},
    )
    assert done.status_code == 200, done.text
    sid = done.json()["student_id"]
    student = (await client.get(f"{P}/students/{sid}", headers=owner)).json()
    assert student["enrolment"]["rte"] is True
    assert student["social_category"] == "obc"
    links = (await client.get(f"{P}/students/{sid}/guardians", headers=owner)).json()["items"]
    assert sorted(g["relation"] for g in links) == ["father", "mother"]
    sibs = (await client.get(f"{P}/students/{sid}/siblings", headers=owner)).json()
    assert [s["id"] for s in sibs["items"]] == [older.json()["id"]]
    docs = (await client.get(f"{P}/students/{sid}/documents", headers=owner)).json()
    assert [d["kind"] for d in docs["items"]] == ["birth_certificate"]
    final = (await client.get(f"{AD}/applications/{app['id']}", headers=owner)).json()
    assert final["status"] == "enrolled"
    assert final["student_id"] == sid


async def test_public_form_needs_the_phone_code(client: AsyncClient) -> None:
    setup, owner, _, _, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 40}]
    )
    base = f"/api/v1/public/admissions/{setup.org_id}/{setup.jaipur}"
    listed = (await client.get(f"{base}/cycles")).json()["items"]
    assert [c["id"] for c in listed] == [cycle["id"]]
    assert listed[0]["grades"] == [{"grade_level": "1", "rte": True}]
    phone = random_phone()
    cid = (await client.post(f"{base}/otp", json={"phone": phone})).json()["challenge_id"]
    code = fake_inbox()[normalise_phone(phone)][-1]
    form = {
        "cycle_id": cycle["id"],
        "grade_level": "1",
        "challenge_id": cid,
        "child": {"first_name": "Zara", "birth_date": "2019-04-04", "gender": "female"},
        "guardians": [{"relation": "mother", "first_name": "Sana", "phone": phone}],
    }
    bad = await client.post(f"{base}/applications", json={**form, "code": "000000"})
    assert bad.status_code == 422
    other = await client.post(
        f"{base}/applications",
        json={
            **form,
            "code": code,
            "guardians": [{"relation": "mother", "first_name": "Sana", "phone": random_phone()}],
        },
    )
    assert other.json()["error"]["code"] in ("admissions.phone_mismatch", "auth.code_invalid")
    cid = (await client.post(f"{base}/otp", json={"phone": phone})).json()["challenge_id"]
    code = fake_inbox()[normalise_phone(phone)][-1]
    ok = await client.post(f"{base}/applications", json={**form, "challenge_id": cid, "code": code})
    assert ok.status_code == 201, ok.text
    assert ok.json()["status"] == "submitted"
    reuse = await client.post(
        f"{base}/applications", json={**form, "challenge_id": cid, "code": code}
    )
    assert reuse.status_code == 422
    staff_view = (
        await client.get(f"{AD}/applications", headers=owner, params={"cycle_id": cycle["id"]})
    ).json()["items"]
    assert [a["source"] for a in staff_view] == ["public"]
