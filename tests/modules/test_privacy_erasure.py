"""Families' deletion requests carried out by the system (plan, second person, erasure),
legal holds, proof for paper consent, append-only consent records, and PEN and APAAR ID shown
only to roles that need them."""

import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.clock import school_today
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from tests.attendance_helpers import att_school
from tests.fees_helpers import F, fee_school, kid, staff
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def test_every_retention_rule_is_written_up() -> None:
    from app.modules.people.retention import RULES

    doc = (Path(__file__).parents[2] / "docs" / "retention.md").read_text()
    missing = [r.key for r in RULES if f"`{r.key}`" not in doc]
    assert missing == []
    assert {r.action for r in RULES} <= {"erase", "keep", "minimal"}


async def _guardian(
    client: AsyncClient, owner: dict[str, str], student_id: str, relation: str, **extra: Any
) -> dict[str, Any]:
    g = await client.post(
        f"{P}/students/{student_id}/guardians",
        headers=owner,
        json={
            "relation": relation,
            "guardian": {
                "first_name": "Neha" if relation == "mother" else "Ravi",
                "last_name": "Rao",
                "phones": [random_phone()],
                "email": f"{relation}{uuid.uuid4().hex[:6]}@example.com",
                "income_band": "3l_5l",
                "occupation": "Teacher",
            },
            **extra,
        },
    )
    assert g.status_code in (200, 201), g.text
    return dict(g.json()["items"][-1])


async def _invite(client: AsyncClient, owner: dict[str, str], setup, gid: str):  # type: ignore[no-untyped-def]
    inv = await client.post(f"{P}/guardians/{gid}/invite", headers=owner)
    assert inv.status_code in (200, 201), inv.text
    acct = uuid.UUID(inv.json()["account_id"])
    return acct, bearer(await token_for(setup.org_id, acct))


async def _ask_erasure(client: AsyncClient, parent: dict[str, str], student_id: str) -> str:
    r = await client.post(
        "/api/v1/me/data-requests",
        headers=parent,
        json={"student_id": student_id, "kind": "erasure", "detail": "Please delete our data"},
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def _plan(client: AsyncClient, h: dict[str, str], rid: str) -> dict[str, Any]:
    r = await client.post(f"{P}/data-requests/{rid}/erasure-plan", headers=h)
    assert r.status_code == 200, r.text
    plan: dict[str, Any] = r.json()["plan"]
    return plan


async def _sql(org_id: uuid.UUID, sql: str, **params: Any) -> Any:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        res = await db.execute(text(sql), params)
        return res.all() if res.returns_rows else None


async def test_erasure_end_to_end(client: AsyncClient) -> None:
    setup, owner, _year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    k, sibling = kids
    principal = await staff(setup, "principal")

    # What the school holds: identity numbers, health, guardians, an account, a paper consent.
    r = await client.post(
        f"{P}/students/{k['id']}/identity",
        headers=owner,
        json={"aadhaar": "2345 6789 0124", "pen": "12345678901", "apaar_id": "123456789012"},
    )
    assert r.status_code == 200, r.text
    r = await client.patch(
        f"{P}/students/{k['id']}",
        headers=owner,
        json={"blood_group": "B+", "cwsn": True, "impairment_code": 2, "social_category": "obc"},
    )
    assert r.status_code == 200, r.text
    mother = await _guardian(client, owner, k["id"], "mother")
    father = await _guardian(client, owner, k["id"], "father")
    # The father is also the sibling's guardian, so his details must stay.
    r = await client.post(
        f"{P}/students/{sibling['id']}/guardians",
        headers=owner,
        json={"relation": "father", "guardian_id": father["id"]},
    )
    assert r.status_code in (200, 201), r.text
    mum_acct, parent = await _invite(client, owner, setup, mother["id"])
    proof = await client.post(f"{P}/students/{k['id']}/consents/proof", headers=owner, content=PNG)
    assert proof.status_code == 201, proof.text
    r = await client.post(
        f"{P}/students/{k['id']}/consents",
        headers=owner,
        json={
            "purpose": "photo_public",
            "given": True,
            "method": "paper",
            "note": "Signed at the PTM",
            "proof_document_id": proof.json()["id"],
        },
    )
    assert r.status_code == 201, r.text

    rid = await _ask_erasure(client, parent, k["id"])
    # Done by hand is no longer possible.
    by_hand = await client.post(
        f"{P}/data-requests/{rid}/answer",
        headers=owner,
        json={"status": "done", "response": "Deleted"},
    )
    assert by_hand.json()["error"]["code"] == "people.erasure_needs_plan"

    # Still on the roll: the plan says so and nothing can be approved.
    plan = await _plan(client, owner, rid)
    assert [b["code"] for b in plan["blockers"]] == ["still_enrolled"]
    goes = {x["rule"]: x for x in plan["erase"]}
    stays = {x["rule"]: x for x in plan["keep"]}
    assert goes["identity_numbers"]["count"] == 3  # Aadhaar, its last four, APAAR
    assert goes["documents"]["count"] == 1
    assert goes["accounts"]["count"] == 1
    assert "admission_register" in stays
    assert stays["admission_register"]["minimal"] is True
    assert {g["relation"]: g["action"] for g in plan["guardians"]} == {
        "mother": "erase",
        "father": "keep",
    }
    blocked = await client.post(
        f"{P}/data-requests/{rid}/erasure-approve",
        headers=principal,
        json={"fingerprint": plan["fingerprint"], "response": "Your data was deleted"},
    )
    assert blocked.json()["error"]["code"] == "people.erasure_blocked"

    left = await client.post(
        f"{P}/students/{k['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Family moved to Pune", "kind": "relocation"},
    )
    assert left.status_code == 200, left.text

    # A legal hold stops it too, until it is lifted.
    hold = await client.put(
        f"{P}/students/{k['id']}/legal-hold",
        headers=owner,
        json={"reason": "District court case 45/2026"},
    )
    assert hold.status_code == 200, hold.text
    held = await client.get(
        f"{P}/legal-holds", headers=owner, params={"school_id": str(setup.jaipur)}
    )
    assert [h["student_id"] for h in held.json()["items"]] == [k["id"]]
    plan = await _plan(client, owner, rid)
    assert [b["code"] for b in plan["blockers"]] == ["legal_hold"]
    r = await client.delete(f"{P}/students/{k['id']}/legal-hold", headers=owner)
    assert r.json()["reason"] is None

    plan = await _plan(client, owner, rid)
    assert plan["blockers"] == []
    same = await client.post(
        f"{P}/data-requests/{rid}/erasure-approve",
        headers=owner,
        json={"fingerprint": plan["fingerprint"], "response": "Your data was deleted"},
    )
    assert same.json()["error"]["code"] == "people.erasure_same_person"
    stale = await client.post(
        f"{P}/data-requests/{rid}/erasure-approve",
        headers=principal,
        json={"fingerprint": "0" * 64, "response": "Your data was deleted"},
    )
    assert stale.json()["error"]["code"] == "people.erasure_plan_changed"
    ok = await client.post(
        f"{P}/data-requests/{rid}/erasure-approve",
        headers=principal,
        json={"fingerprint": plan["fingerprint"], "response": "Your data was deleted"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "done"
    assert ok.json()["plan"]["done"]["identity_numbers"] == 3

    # What went.
    s = (await client.get(f"{P}/students/{k['id']}", headers=owner)).json()
    assert s["aadhaar"] is None
    assert s["apaar_id"] is None
    assert s["name_as_aadhaar"] is None
    assert s["blood_group"] is None
    assert s["impairment_code"] is None
    # What stayed: the register entry and the UDISE+ figures.
    assert s["first_name"] == k["first_name"]
    assert s["admission_number"] == k["admission_number"]
    assert s["pen"] == "12345678901"
    assert s["social_category"] == "obc"
    assert s["cwsn"] is True
    assert s["status"] == "left"
    links = (await client.get(f"{P}/students/{k['id']}/guardians", headers=owner)).json()["items"]
    by_rel = {g["relation"]: g for g in links}
    assert by_rel["mother"]["first_name"] == "Neha"
    assert by_rel["mother"]["phones"] == []
    assert by_rel["mother"]["email"] is None
    assert by_rel["father"]["phones"]
    assert by_rel["father"]["email"]
    acct = await _sql(
        setup.org_id, "SELECT status FROM user_account WHERE id = :a", a=str(mum_acct)
    )
    assert acct[0][0] == "disabled"
    logins = await _sql(
        setup.org_id, "SELECT count(*) FROM login_identity WHERE account_id = :a", a=str(mum_acct)
    )
    assert logins[0][0] == 0
    docs = (await client.get(f"{P}/students/{k['id']}/documents", headers=owner)).json()
    assert docs["items"] == []
    consents = (await client.get(f"{P}/students/{k['id']}/consents", headers=owner)).json()
    assert consents["current"]["photo_public"] is True  # the history stays
    assert consents["history"][0]["proof"] == "missing"
    rows = await _sql(
        setup.org_id, "SELECT note FROM consent_record WHERE student_id = :s", s=k["id"]
    )
    assert rows == [(None,)]

    # The stored file goes after commit, through the outbox.
    events = await _sql(
        setup.org_id,
        "SELECT payload FROM outbox_event WHERE name = 'people.files.erased' ORDER BY id",
    )
    keys = events[-1][0]["keys"]
    assert len(keys) == 1
    from app.core.config import get_settings
    from app.modules.people import retention

    stored = Path(get_settings().files_dir) / keys[0]
    assert stored.is_file()
    await retention.remove_files(None, {"keys": keys})  # type: ignore[arg-type]
    assert not stored.exists()

    # Audited, with who planned and who approved; never the values.
    ev = await client.get(
        "/api/v1/audit/events", headers=owner, params={"action": "people.data_request.erased"}
    )
    item = ev.json()["items"][0]
    assert item["changes"]["approved_by"] != item["changes"]["planned_by"]
    assert "2345" not in str(item)


async def test_erasure_waits_for_fees(client: AsyncClient) -> None:
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    k = await kid(client, owner, setup, secs["Class 1 A"]["id"])
    r = await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    assert r.status_code in (200, 201, 202), r.text
    mother = await _guardian(client, owner, k["id"], "mother")
    _acct, parent = await _invite(client, owner, setup, mother["id"])
    left = await client.post(
        f"{P}/students/{k['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Family moved to Pune", "kind": "transfer"},
    )
    assert left.status_code == 200, left.text
    rid = await _ask_erasure(client, parent, k["id"])
    plan = await _plan(client, owner, rid)
    dues = [b for b in plan["blockers"] if b["code"] == "open_dues"]
    assert dues
    assert dues[0]["amount"] > 0


async def test_paper_consent_needs_proof(client: AsyncClient) -> None:
    _setup, owner, year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    k = kids[0]
    base = {"purpose": "apaar", "given": True, "method": "paper"}
    bare = await client.post(f"{P}/students/{k['id']}/consents", headers=owner, json=base)
    assert bare.json()["error"]["code"] == "people.consent_proof_needed"
    noted = await client.post(
        f"{P}/students/{k['id']}/consents",
        headers=owner,
        json={**base, "paper_kept_at": "Office file C-12"},
    )
    assert noted.status_code == 201, noted.text
    assert noted.json()["history"][-1]["proof"] == "note"
    # A scan of another pupil's form, or another kind of document, is not proof.
    other = await client.post(
        f"{P}/students/{kids[1]['id']}/consents/proof", headers=owner, content=PNG
    )
    wrong = await client.post(
        f"{P}/students/{k['id']}/consents",
        headers=owner,
        json={**base, "proof_document_id": other.json()["id"]},
    )
    assert wrong.json()["error"]["code"] == "people.consent_proof"
    scan = await client.post(f"{P}/students/{k['id']}/consents/proof", headers=owner, content=PNG)
    assert scan.json()["kind"] == "consent_form"
    done = await client.post(
        f"{P}/students/{k['id']}/consents",
        headers=owner,
        json={**base, "purpose": "whatsapp", "proof_document_id": scan.json()["id"]},
    )
    assert done.status_code == 201, done.text
    over = (await client.get(f"{P}/consents", headers=owner, params={"year_id": year["id"]})).json()
    row = next(x for x in over["items"] if x["student_id"] == k["id"])
    assert row["proof"]["apaar"]["proof"] == "note"
    assert row["proof"]["apaar"]["paper_kept_at"] == "Office file C-12"
    assert row["proof"]["whatsapp"]["proof"] == "scan"
    assert row["proof"]["marketing"] is None
    link = await client.get(
        f"{P}/consents/proof/{row['proof']['whatsapp']['proof_document_id']}/link", headers=owner
    )
    assert link.status_code == 200
    assert link.json()["url"].startswith("/api/v1/files/download")
    # In person and from the app need no proof.
    r = await client.post(
        f"{P}/students/{k['id']}/consents",
        headers=owner,
        json={"purpose": "marketing", "given": False, "method": "in_person"},
    )
    assert r.status_code == 201, r.text


async def test_consent_records_are_append_only(client: AsyncClient) -> None:
    setup, owner, _year, _secs, _sec, kids, _th = await att_school(client, pupils=1)
    k = kids[0]
    r = await client.post(
        f"{P}/students/{k['id']}/consents",
        headers=owner,
        json={"purpose": "apaar", "given": True, "note": "Told at the desk"},
    )
    assert r.status_code == 201, r.text
    for sql in (
        "UPDATE consent_record SET given = false WHERE student_id = :s",
        "UPDATE consent_record SET note = 'changed' WHERE student_id = :s",
        "DELETE FROM consent_record WHERE student_id = :s",
    ):
        with pytest.raises(DBAPIError, match="cannot be changed or deleted"):
            await _sql(setup.org_id, sql, s=k["id"])
    # Deleting the pupil no longer takes the consent history with it.
    with pytest.raises(DBAPIError):
        await _sql(setup.org_id, "DELETE FROM student WHERE id = :s", s=k["id"])
    # The one change allowed: clearing the note, as an erasure does.
    await _sql(
        setup.org_id, "UPDATE consent_record SET note = NULL WHERE student_id = :s", s=k["id"]
    )
    rows = await _sql(
        setup.org_id, "SELECT given, note FROM consent_record WHERE student_id = :s", s=k["id"]
    )
    assert rows == [(True, None)]


async def test_pen_and_apaar_only_for_roles_that_need_them(client: AsyncClient) -> None:
    setup, owner, _year, _secs, _sec, kids, class_teacher = await att_school(client, pupils=1)
    k = kids[0]
    r = await client.post(
        f"{P}/students/{k['id']}/identity",
        headers=owner,
        json={"pen": "12345678901", "apaar_id": "123456789012"},
    )
    assert r.status_code == 200, r.text
    accountant = await staff(setup, "accountant")
    theirs = (await client.get(f"{P}/students/{k['id']}", headers=accountant)).json()
    assert "pen" not in theirs
    assert "apaar_id" not in theirs
    assert theirs["admission_number"] == k["admission_number"]
    ct = (await client.get(f"{P}/students/{k['id']}", headers=class_teacher)).json()
    assert ct["pen"] == "12345678901"
    assert ct["apaar_id"] == "123456789012"
    from app.modules.access.templates import codes_for

    assert "people.student.read_ids" not in codes_for("subject_teacher")
    assert "people.student.read_ids" in codes_for("guardian")
