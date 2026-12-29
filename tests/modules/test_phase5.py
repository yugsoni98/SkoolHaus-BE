"""Phase 5: a pupil's own fees, the progress card for families, names on timetables, and
SMS and WhatsApp in test mode."""

import uuid
from types import SimpleNamespace

import pytest
from httpx import AsyncClient

from app.modules.comms import adapters
from app.modules.comms.adapters import LogOnly, SendError, sms_parts
from app.modules.comms.templates import Resolved
from tests.attendance_helpers import att_school
from tests.comms_helpers import C, comms_on
from tests.exams_helpers import exam_school
from tests.fees_helpers import F, fee_school, kid, staff
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P


async def _pupil_login(org_id: uuid.UUID, person_id: str) -> dict[str, str]:
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
    from app.modules.identity.accounts import NewAccount, create_account

    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        with tenant_scope(TenantContext(org_id=org_id)):
            acct = await create_account(
                db,
                org_id,
                NewAccount(
                    "Pupil", "student", phone=random_phone(), person_id=uuid.UUID(person_id)
                ),
            )
            acct.status = "active"
            acct_id = acct.id
    return bearer(await token_for(org_id, acct_id))


async def _parent_login(client: AsyncClient, owner, setup, student_id: str) -> dict[str, str]:  # type: ignore[no-untyped-def]
    g = await client.post(
        f"{P}/students/{student_id}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [random_phone()]},
        },
    )
    inv = await client.post(f"{P}/guardians/{g.json()['items'][0]['id']}/invite", headers=owner)
    return bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))


async def test_pupil_sees_own_fees_but_cannot_pay(client: AsyncClient) -> None:
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    desk = await staff(setup, "front_desk")
    pay = await client.post(
        f"{F}/payments", headers=desk, json={"student_id": a["id"], "amount": 500, "method": "cash"}
    )
    assert pay.status_code == 201, pay.text
    pupil = await _pupil_login(setup.org_id, a["person_id"])
    mine = (await client.get("/api/v1/me/fees", headers=pupil)).json()["items"]
    assert [m["student_id"] for m in mine] == [a["id"]]
    assert mine[0]["can_pay"] is False
    assert mine[0]["invoices"]
    r = await client.get(f"/api/v1/me/fees/payments/{pay.json()['id']}/receipt.pdf", headers=pupil)
    assert r.status_code == 200
    order = await client.post(
        "/api/v1/me/fees/orders", headers=pupil, json={"student_id": a["id"], "amount": 100}
    )
    assert order.status_code == 404
    parent = await _parent_login(client, owner, setup, a["id"])
    theirs = (await client.get("/api/v1/me/fees", headers=parent)).json()["items"]
    assert theirs[0]["can_pay"] is True


async def test_progress_card_for_parent_and_pupil(client: AsyncClient) -> None:
    s = await exam_school(client, 1)
    k = s.kids[0]
    await client.put(
        "/api/v1/exams/hpc",
        headers=s.class_teacher,
        json={
            "student_id": k["id"],
            "year_id": s.year["id"],
            "term": 1,
            "goal": "effective_communicator",
            "level": "proficient",
        },
    )
    parent = await _parent_login(client, s.owner, s.setup, k["id"])
    got = (
        await client.get("/api/v1/me/hpc", headers=parent, params={"student_id": k["id"]})
    ).json()
    assert got["my_part"] == "parent"
    assert got["year_id"] == s.year["id"]
    assert got["goals"] == ["health_wellbeing", "effective_communicator", "involved_learner"]
    assert [(x["goal"], x["source"]) for x in got["items"]] == [
        ("effective_communicator", "teacher")
    ]
    pupil = await _pupil_login(s.setup.org_id, k["person_id"])
    me = (await client.get("/api/v1/me/hpc", headers=pupil, params={"student_id": k["id"]})).json()
    assert me["my_part"] == "self"
    stranger = await client.get(
        "/api/v1/me/hpc", headers=parent, params={"student_id": str(uuid.uuid4())}
    )
    assert stranger.status_code == 404


async def test_test_mode_logs_sms_and_whatsapp(client: AsyncClient) -> None:
    setup, owner, *_ = await att_school(client, pupils=1)
    await comms_on(client, owner, setup)
    school = str(setup.jaipur)
    body = {"school_id": school, "channel": "sms", "to": "+919812345678", "key": "absence_alert"}
    not_test = await client.post(f"{C}/test-send", headers=owner, json=body)
    assert not_test.json()["error"]["code"] == "comms.not_test"
    for ch in ("sms", "whatsapp"):
        r = await client.put(
            f"{C}/providers",
            headers=owner,
            json={"school_id": school, "channel": ch, "provider": "test"},
        )
        assert r.status_code == 200, r.text
    listed = (
        await client.get(f"{C}/providers", headers=owner, params={"school_id": school})
    ).json()
    assert {(p["channel"], p["provider"]) for p in listed["items"]} >= {
        ("sms", "test"),
        ("whatsapp", "test"),
    }
    assert listed["test_mode_allowed"] is True
    values = {"student": "Asha", "school": "Jaipur", "date": "29 Dec"}
    sent = await client.post(f"{C}/test-send", headers=owner, json={**body, "values": values})
    assert sent.status_code == 201, sent.text
    m = sent.json()
    assert (m["status"], m["test"], m["parts"], m["cost"]) == ("delivered", True, 1, 0)
    assert m["body"] == "Dear parent, Asha is absent at Jaipur today, 29 Dec."
    hi = await client.post(
        f"{C}/test-send",
        headers=owner,
        json={**body, "channel": "whatsapp", "language": "hi", "values": values},
    )
    assert hi.json()["status"] == "delivered", hi.text
    no_tpl = await client.post(f"{C}/test-send", headers=owner, json={**body, "key": "fee_due"})
    assert no_tpl.json()["error"]["code"] == "comms.no_template"
    log = (await client.get(f"{C}/messages", headers=owner, params={"school_id": school})).json()
    assert sum(1 for x in log["items"] if x["test"]) == 2


async def test_test_mode_checks_like_a_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    sms = Resolved("absence_alert", "sms", "en", None, "Hi {{student}}")
    t = LogOnly("sms", {}, {})
    with pytest.raises(SendError, match="DLT"):
        await t.send("+919812345678", "Hi", sms, {})
    sms_ok = Resolved(
        "absence_alert", "sms", "en", None, "Hi", dlt_template_id="1", sender="SKOOLH"
    )
    assert (await t.send("+919812345678", "Hi", sms_ok, {})).startswith("test.sms.")
    with pytest.raises(SendError, match="WhatsApp"):
        await LogOnly("whatsapp", {}, {}).send("+919812345678", "Hi", sms, {})
    assert sms_parts("a" * 160) == 1
    assert sms_parts("a" * 161) == 2
    assert sms_parts("अ" * 71) == 2
    monkeypatch.setattr(adapters, "get_settings", lambda: SimpleNamespace(is_deployed=True))
    with pytest.raises(SendError, match="live"):
        LogOnly("sms", {}, {})


async def test_timetable_carries_teacher_names_and_rooms(client: AsyncClient) -> None:
    from tests.modules.test_timetable import TT, tt_school

    setup, owner, year, secs, teachers, subjects = await tt_school(client)
    tt = (
        await client.post(
            f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 1"}
        )
    ).json()
    room = await client.post(
        f"{TT}/rooms",
        headers=owner,
        json={"school_id": str(setup.jaipur), "code": "LAB-1", "name": "Science lab"},
    )
    a6 = secs["Class 6 A"]["id"]
    put = await client.put(
        f"{TT}/timetables/{tt['id']}/slots",
        headers=owner,
        json={
            "section_id": a6,
            "day": 0,
            "period": 1,
            "subject_id": subjects[0],
            "teacher_id": teachers[subjects[0]],
            "room_id": room.json()["id"],
        },
    )
    assert put.status_code == 200, put.text
    grid = (
        await client.get(f"{TT}/timetables/{tt['id']}", headers=owner, params={"section_id": a6})
    ).json()
    slot = grid["slots"][0]
    assert slot["teacher"]
    assert slot["room"] == "LAB-1"
    assert slot["subject_name"]
