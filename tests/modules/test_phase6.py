"""Phase 6: consents from the app, families' data requests with a data copy, and the APAAR
checklist and ID import."""

import io
import json
import uuid

from httpx import AsyncClient
from openpyxl import load_workbook

from tests.attendance_helpers import att_school
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P


async def _parent(client: AsyncClient, owner, setup, student_id: str, relation: str = "mother"):  # type: ignore[no-untyped-def]
    g = await client.post(
        f"{P}/students/{student_id}/guardians",
        headers=owner,
        json={
            "relation": relation,
            "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [random_phone()]},
        },
    )
    assert g.status_code in (200, 201), g.text
    inv = await client.post(f"{P}/guardians/{g.json()['items'][-1]['id']}/invite", headers=owner)
    return bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))


async def _pupil(org_id: uuid.UUID, person_id: str) -> dict[str, str]:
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


async def test_consents_from_the_app(client: AsyncClient) -> None:
    setup, owner, year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    k = kids[0]
    parent = await _parent(client, owner, setup, k["id"])
    mine = (await client.get("/api/v1/me/privacy", headers=parent)).json()
    assert mine["children"][0]["can_consent"] is True
    assert mine["children"][0]["consents"]["current"]["apaar"] is None
    r = await client.post(
        "/api/v1/me/consents",
        headers=parent,
        json={"student_id": k["id"], "purpose": "apaar", "given": True},
    )
    assert r.status_code == 201, r.text
    assert r.json()["current"]["apaar"] is True
    assert r.json()["history"][0]["method"] == "app"
    over = (await client.get(f"{P}/consents", headers=owner, params={"year_id": year["id"]})).json()
    row = next(x for x in over["items"] if x["student_id"] == k["id"])
    assert row["consents"]["apaar"] is True
    sheet = await client.get(
        f"{P}/consents", headers=owner, params={"year_id": year["id"], "format": "csv"}
    )
    assert "Given" in sheet.content.decode("utf-8-sig")
    pupil = await _pupil(setup.org_id, k["person_id"])
    theirs = (await client.get("/api/v1/me/privacy", headers=pupil)).json()["children"][0]
    assert theirs["can_consent"] is False
    no = await client.post(
        "/api/v1/me/consents",
        headers=pupil,
        json={"student_id": k["id"], "purpose": "marketing", "given": True},
    )
    assert no.status_code == 404
    other = await client.post(
        "/api/v1/me/consents",
        headers=parent,
        json={"student_id": kids[1]["id"], "purpose": "apaar", "given": True},
    )
    assert other.status_code == 404


async def test_data_copy_request_end_to_end(client: AsyncClient) -> None:
    setup, owner, _year, _secs, _sec, kids, _th = await att_school(client, pupils=1)
    k = kids[0]
    parent = await _parent(client, owner, setup, k["id"])
    ask = await client.post(
        "/api/v1/me/data-requests", headers=parent, json={"student_id": k["id"], "kind": "copy"}
    )
    assert ask.status_code == 201, ask.text
    rid = ask.json()["id"]
    again = await client.post(
        "/api/v1/me/data-requests", headers=parent, json={"student_id": k["id"], "kind": "copy"}
    )
    assert again.json()["error"]["code"] == "people.data_request_open"
    vague = await client.post(
        "/api/v1/me/data-requests", headers=parent, json={"student_id": k["id"], "kind": "erasure"}
    )
    assert vague.json()["error"]["code"] == "people.data_request_detail"
    listed = (
        await client.get(
            f"{P}/data-requests", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"]
    assert [x["id"] for x in listed] == [rid]
    early = await client.post(
        f"{P}/data-requests/{rid}/answer",
        headers=owner,
        json={"status": "done", "response": "Here is the copy"},
    )
    assert early.json()["error"]["code"] == "people.data_request_no_copy"
    not_yet = await client.get(f"/api/v1/me/data-requests/{rid}/copy", headers=parent)
    assert not_yet.status_code == 404
    made = await client.post(f"{P}/data-requests/{rid}/copy", headers=owner)
    assert made.json()["has_copy"] is True, made.text
    done = await client.post(
        f"{P}/data-requests/{rid}/answer",
        headers=owner,
        json={"status": "done", "response": "Here is the copy"},
    )
    assert done.json()["status"] == "done"
    link = (await client.get(f"/api/v1/me/data-requests/{rid}/copy", headers=parent)).json()
    got = await client.get(link["url"], headers=parent)
    assert got.status_code == 200
    data = json.loads(got.content)
    assert data["student"]["admission_number"] == k["admission_number"]
    assert data["guardians"][0]["relation"] == "mother"
    assert "phones" not in json.dumps(data["guardians"])
    stranger = await _parent(client, owner, setup, k["id"], "father")
    other = await client.get(f"/api/v1/me/data-requests/{rid}/copy", headers=stranger)
    assert other.status_code == 404
    closed = await client.post(
        f"{P}/data-requests/{rid}/answer",
        headers=owner,
        json={"status": "refused", "response": "Not possible"},
    )
    assert closed.json()["error"]["code"] == "people.data_request_closed"


async def test_apaar_checklist_and_id_import(client: AsyncClient) -> None:
    setup, owner, year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    file = await client.get(f"{P}/exports/apaar", headers=owner, params={"year_id": year["id"]})
    assert file.status_code == 200, file.text
    ws = load_workbook(io.BytesIO(file.content)).worksheets[0]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    assert rows[0][0] == "admission_number"
    assert "parent's consent" in rows[1][-1]
    a, b = kids[0]["admission_number"], kids[1]["admission_number"]
    bad = f"admission_number,apaar_id\n{a},123\nNOPE,123456789012\n".encode()
    r = await client.post(
        f"{P}/imports/apaar", headers=owner, params={"school_id": str(setup.jaipur)}, content=bad
    )
    assert len(r.json()["problems"]) == 2, r.text
    good = f"admission_number,apaar_id\n{a},123456789012\n{b},123456789013\n".encode()
    check = await client.post(
        f"{P}/imports/apaar", headers=owner, params={"school_id": str(setup.jaipur)}, content=good
    )
    assert check.json() == {"rows": 2, "problems": [], "saved": False}
    save = await client.post(
        f"{P}/imports/apaar",
        headers=owner,
        params={"school_id": str(setup.jaipur), "check_only": "false"},
        content=good,
    )
    assert save.json()["saved"] is True
    csv = await client.get(
        f"{P}/exports/apaar", headers=owner, params={"year_id": year["id"], "format": "csv"}
    )
    assert "123456789012" in csv.content.decode("utf-8-sig")
