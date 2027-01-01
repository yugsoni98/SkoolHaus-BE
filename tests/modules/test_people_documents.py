import uuid

import pytest
from httpx import AsyncClient

from tests.access_helpers import make_member
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P, add_student, school_year

PDF = b"%PDF-1.7\n" + b"0" * 2000
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


async def test_documents_checklist_verify_and_links(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    s = await add_student(
        client,
        owner,
        setup.jaipur,
        None,
        enrolment={"section_id": secs["Class 6 A"]["id"], "previous_status": "other_school"},
    )
    docs = (await client.get(f"{P}/students/{s['id']}/documents", headers=owner)).json()
    assert docs["checklist"] == [
        {"kind": "birth_certificate", "status": "pending"},
        {"kind": "photo", "status": "pending"},
        {"kind": "transfer_certificate", "status": "pending"},
    ]
    bad = await client.post(
        f"{P}/students/{s['id']}/documents",
        headers=owner,
        params={"kind": "birth_certificate"},
        content=b"<script>",
    )
    assert bad.json()["error"]["code"] == "file.type"
    up = await client.post(
        f"{P}/students/{s['id']}/documents",
        headers=owner,
        params={"kind": "birth_certificate", "name": "bc.pdf"},
        content=PDF,
    )
    assert up.status_code == 201, up.text
    photo = await client.post(
        f"{P}/students/{s['id']}/documents", headers=owner, params={"kind": "photo"}, content=PNG
    )
    assert photo.status_code == 201
    no_reason = await client.patch(
        f"{P}/documents/{up.json()['id']}", headers=owner, json={"status": "rejected"}
    )
    assert no_reason.json()["error"]["code"] == "people.document_reason"
    ok = await client.patch(
        f"{P}/documents/{up.json()['id']}", headers=owner, json={"status": "verified"}
    )
    assert ok.json()["status"] == "verified"
    docs = (await client.get(f"{P}/students/{s['id']}/documents", headers=owner)).json()
    assert [c["status"] for c in docs["checklist"]] == ["verified", "received", "pending"]

    link = (await client.get(f"{P}/documents/{up.json()['id']}/link", headers=owner)).json()
    got = await client.get(link["url"])
    assert got.content == PDF
    assert link["expires_in"] == 300

    # A teacher of another section can't open it; one who teaches the child can't upload.
    teacher = bearer(
        await token_for(setup.org_id, await make_member(setup, "class_teacher", "sections"))
    )
    assert (
        await client.get(f"{P}/documents/{up.json()['id']}/link", headers=teacher)
    ).status_code == 403
    desk = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "front_desk", "schools", [setup.jaipur])
        )
    )
    assert (
        await client.get(f"{P}/documents/{up.json()['id']}/link", headers=desk)
    ).status_code == 200
    assert (
        await client.post(
            f"{P}/students/{s['id']}/documents", headers=desk, params={"kind": "photo"}, content=PNG
        )
    ).status_code == 403
    ajmer = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        )
    )
    assert (
        await client.get(f"{P}/documents/{up.json()['id']}/link", headers=ajmer)
    ).status_code == 404


async def test_consents_keep_history_and_guardians_record_their_own(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    s = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"])
    r = await client.post(
        f"{P}/students/{s['id']}/guardians",
        headers=owner,
        json={"relation": "father", "guardian": {"first_name": "Raj", "phones": [random_phone()]}},
    )
    gid = r.json()["items"][0]["id"]
    acct = (await client.post(f"{P}/guardians/{gid}/invite", headers=owner)).json()["account_id"]
    gh = bearer(await token_for(setup.org_id, uuid.UUID(acct)))
    given = await client.post(
        f"{P}/students/{s['id']}/consents",
        headers=gh,
        json={"purpose": "apaar", "given": True, "method": "app"},
    )
    assert given.status_code == 201, given.text
    assert given.json()["current"]["apaar"] is True
    assert given.json()["history"][0]["guardian_id"] == gid
    withdrawn = await client.post(
        f"{P}/students/{s['id']}/consents",
        headers=gh,
        json={"purpose": "apaar", "given": False, "method": "app"},
    )
    body = withdrawn.json()
    assert body["current"]["apaar"] is False
    assert [h["given"] for h in body["history"]] == [True, False]
    other = await add_student(client, owner, setup.jaipur, secs["Class 6 A"]["id"], "Om")
    assert (
        await client.post(
            f"{P}/students/{other['id']}/consents",
            headers=gh,
            json={"purpose": "apaar", "given": True},
        )
    ).status_code == 404
    staff = await client.post(
        f"{P}/students/{s['id']}/consents",
        headers=owner,
        json={
            "purpose": "photo_public",
            "given": True,
            "method": "paper",
            "guardian_id": gid,
            "paper_kept_at": "Office file C-12",
        },
    )
    assert staff.json()["current"]["photo_public"] is True
