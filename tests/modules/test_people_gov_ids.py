"""PEN and APAAR ID stored encrypted like Aadhaar: the raw columns never hold the number, a
keyed index still finds the pupil, key rotation still reads old values, the full numbers go
only to those allowed and into the UDISE+ and APAAR files, and migration 0047 moves old
plain rows."""

import csv
import hashlib
import io
import json
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, text

from app.core.clock import school_today
from app.core.crypto import blind_index, decrypt_field
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from tests.admissions_helpers import AD, open_cycle
from tests.attendance_helpers import att_school
from tests.conftest import alembic_config
from tests.fees_helpers import staff
from tests.identity_helpers import random_phone
from tests.people_helpers import P

PEN, APAAR = "12345678901", "123456789012"


async def _sql(org_id: uuid.UUID, sql: str, **params: Any) -> Any:
    async with unit_of_work() as db:
        await apply_tenant(db, org_id)
        res = await db.execute(text(sql), params)
        return res.all() if res.returns_rows else None


async def _ids(client: AsyncClient, h: dict[str, str], sid: str, **body: str) -> None:
    r = await client.post(f"{P}/students/{sid}/identity", headers=h, json=body)
    assert r.status_code == 200, r.text


async def test_the_stored_columns_never_hold_the_numbers(client: AsyncClient) -> None:
    setup, owner, _year, _secs, _sec, kids, _th = await att_school(client, pupils=1)
    k = kids[0]
    await _ids(client, owner, k["id"], pen=PEN, apaar_id=APAAR)
    cols = {
        r[0]
        for r in await _sql(
            setup.org_id,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'student'",
        )
    }
    assert "pen" not in cols
    assert "apaar_id" not in cols
    [row] = await _sql(
        setup.org_id,
        "SELECT pen_enc, pen_index, pen_last4, apaar_enc, apaar_index, apaar_last4, "
        "search_text FROM student WHERE id = :s",
        s=k["id"],
    )
    pen_enc, pen_index, pen_last4, apaar_enc, apaar_index, apaar_last4, search = row
    for stored, plain in ((pen_enc, PEN), (apaar_enc, APAAR), (pen_index, PEN)):
        assert plain not in stored
    assert decrypt_field(pen_enc) == PEN
    assert decrypt_field(apaar_enc) == APAAR
    # A keyed index, never a plain hash anyone could work out from the number.
    assert pen_index != hashlib.sha256(PEN.encode()).hexdigest()
    assert pen_index == blind_index(PEN, "pen")
    assert apaar_index == blind_index(APAAR, "apaar")
    assert (pen_last4, apaar_last4) == ("8901", "9012")
    assert PEN not in search
    # Those allowed still see them in full.
    shown = (await client.get(f"{P}/students/{k['id']}", headers=owner)).json()
    assert (shown["pen"], shown["apaar_id"]) == (PEN, APAAR)


async def test_a_pupil_is_still_found_by_pen_or_apaar(client: AsyncClient) -> None:
    setup, owner, _year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    k, other = kids
    await _ids(client, owner, k["id"], pen=PEN, apaar_id=APAAR)
    base = {"school_id": str(setup.jaipur), "first_name": "Someone", "phones": []}
    found = (
        await client.post(
            f"{P}/students/matches", headers=owner, json={**base, "pen": PEN, "apaar_id": APAAR}
        )
    ).json()["items"]
    assert [(m["student_id"], m["reasons"]) for m in found] == [(k["id"], ["apaar", "pen"])]
    for q in (PEN, APAAR):
        listed = (await client.get(f"{P}/students", headers=owner, params={"q": q})).json()
        assert [s["id"] for s in listed["items"]] == [k["id"]]
    # The same APAAR ID can't go on a second pupil.
    taken = await client.post(
        f"{P}/students/{other['id']}/identity", headers=owner, json={"apaar_id": APAAR}
    )
    assert taken.json()["error"]["code"] == "people.apaar_taken"
    # The APAAR import knows the number the pupil already has, and a different one.
    a = k["admission_number"]
    same = await client.post(
        f"{P}/imports/apaar",
        headers=owner,
        params={"school_id": str(setup.jaipur)},
        content=f"admission_number,apaar_id\n{a},{APAAR}\n".encode(),
    )
    assert same.json()["problems"] == [], same.text
    differs = await client.post(
        f"{P}/imports/apaar",
        headers=owner,
        params={"school_id": str(setup.jaipur)},
        content=f"admission_number,apaar_id\n{a},999988887777\n".encode(),
    )
    assert differs.json()["problems"][0]["problem"] == "This student already has another APAAR ID"


async def test_values_written_under_an_old_key_read_after_rotation(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core import config

    base = config.get_settings()

    def use(keys: str) -> None:
        s = base.model_copy(update={"identity_encryption_key": keys})
        monkeypatch.setattr("app.core.crypto.get_settings", lambda: s)

    old, new = "o" * 44, "n" * 44
    setup, owner, _year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    k, other = kids
    try:
        await _rotation(client, owner, setup, k, other, use, old, new)
    finally:  # numbers under these made-up keys would stop other tests' migrations
        await _sql(
            setup.org_id,
            "UPDATE student SET pen_enc = NULL, pen_index = NULL, pen_last4 = NULL, "
            "apaar_enc = NULL, apaar_index = NULL, apaar_last4 = NULL WHERE id = :s",
            s=k["id"],
        )


async def _rotation(  # type: ignore[no-untyped-def]
    client: AsyncClient, owner: dict[str, str], setup, k, other, use, old: str, new: str
) -> None:
    use(old)
    await _ids(client, owner, k["id"], pen=PEN, apaar_id=APAAR)
    use(f"{new},{old}")  # the new key in front, the old one kept
    shown = (await client.get(f"{P}/students/{k['id']}", headers=owner)).json()
    assert (shown["pen"], shown["apaar_id"]) == (PEN, APAAR)
    base_match = {"school_id": str(setup.jaipur), "first_name": "X", "phones": []}
    found = (
        await client.post(f"{P}/students/matches", headers=owner, json={**base_match, "pen": PEN})
    ).json()["items"]
    assert [m["student_id"] for m in found] == [k["id"]]
    # The unique index can't see a duplicate across keys; the check before saving does.
    taken = await client.post(
        f"{P}/students/{other['id']}/identity", headers=owner, json={"apaar_id": APAAR}
    )
    assert taken.json()["error"]["code"] == "people.apaar_taken"
    # Saved again, the numbers move to the newest key.
    await _ids(client, owner, k["id"], pen=PEN, apaar_id=APAAR)
    [(index,)] = await _sql(setup.org_id, "SELECT pen_index FROM student WHERE id = :s", s=k["id"])
    assert index == blind_index(PEN, "pen")
    use(new)
    shown = (await client.get(f"{P}/students/{k['id']}", headers=owner)).json()
    assert shown["pen"] == PEN


async def test_full_numbers_only_in_the_files_and_for_those_allowed(client: AsyncClient) -> None:
    setup, owner, year, _secs, _sec, kids, _th = await att_school(client, pupils=1)
    k = kids[0]
    await _ids(client, owner, k["id"], pen=PEN, apaar_id=APAAR)
    udise = (
        await client.post(f"{P}/exports/udise", headers=owner, params={"year_id": year["id"]})
    ).json()
    row = next(
        csv.DictReader(io.StringIO((await client.get(udise["url"])).content.decode("utf-8-sig")))
    )
    assert (row["pen"], row["apaar_id"]) == (PEN, APAAR)
    checklist = await client.get(
        f"{P}/exports/apaar", headers=owner, params={"year_id": year["id"], "format": "csv"}
    )
    body = checklist.content.decode("utf-8-sig")
    assert PEN in body
    assert APAAR in body

    # The transfer certificate keeps them sealed; full for the office, masked for accounts.
    left = await client.post(
        f"{P}/students/{k['id']}/leave",
        headers=owner,
        json={"on": str(school_today()), "reason": "Family moved to Chennai"},
    )
    assert left.status_code == 200, left.text
    tc = await client.post(
        f"{P}/students/{k['id']}/transfer-certificate", headers=owner, json={"dues_cleared": True}
    )
    assert tc.status_code == 201, tc.text
    assert (tc.json()["fields"]["pen"], tc.json()["fields"]["apaar_id"]) == (PEN, APAAR)
    [(fields,)] = await _sql(
        setup.org_id, "SELECT fields FROM transfer_certificate WHERE student_id = :s", s=k["id"]
    )
    raw = json.dumps(fields)
    assert PEN not in raw
    assert APAAR not in raw
    accountant = await staff(setup, "accountant")
    theirs = (
        await client.get(f"{P}/students/{k['id']}/transfer-certificates", headers=accountant)
    ).json()["items"][0]["fields"]
    assert (theirs["pen"], theirs["apaar_id"]) == ("XXXXXXXX8901", "XXXXXXXX9012")
    pdf = await client.get(
        f"/api/v1/people/transfer-certificates/{tc.json()['id']}/pdf", headers=owner
    )
    assert pdf.status_code == 200


async def test_an_application_keeps_the_numbers_sealed(client: AsyncClient) -> None:
    setup, owner, _, secs, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 40}]
    )
    r = await client.post(
        f"{AD}/applications",
        headers=owner,
        json={
            "cycle_id": cycle["id"],
            "grade_level": "1",
            "child": {
                "first_name": "Anya",
                "last_name": "Gupta",
                "birth_date": "2019-01-15",
                "gender": "female",
                "pen": PEN,
                "apaar_id": APAAR,
            },
            "guardians": [{"relation": "mother", "first_name": "Ritu", "phone": random_phone()}],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["child"]["pen"] == "XXXXXXXX8901"
    [(child,)] = await _sql(
        setup.org_id, "SELECT child FROM application WHERE id = :a", a=r.json()["id"]
    )
    assert PEN not in json.dumps(child)
    assert APAAR not in json.dumps(child)
    for to in ("verified", "offered", "accepted"):
        moved = await client.post(
            f"{AD}/applications/{r.json()['id']}/status", headers=owner, json={"to": to}
        )
        assert moved.status_code == 200, moved.text
    done = await client.post(
        f"{AD}/applications/{r.json()['id']}/enrol",
        headers=owner,
        json={"section_id": secs["Class 1 A"]["id"]},
    )
    assert done.status_code == 200, done.text
    shown = (await client.get(f"{P}/students/{done.json()['student_id']}", headers=owner)).json()
    assert (shown["pen"], shown["apaar_id"]) == (PEN, APAAR)


async def test_migration_0047_moves_plain_rows_and_back(client: AsyncClient) -> None:
    """Rows written before 0047 (plain PEN and APAAR, plain copies in a certificate and an
    application) are sealed by the upgrade; the downgrade puts the plain values back."""
    from alembic import command

    from app.core.db.engine import get_engine

    setup, owner, _year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    k, other = kids
    await _ids(client, owner, k["id"], pen=PEN, apaar_id=APAAR)
    await get_engine().dispose()
    cfg = alembic_config()
    command.downgrade(cfg, "0046")
    sync = create_engine(cfg.attributes["url"])
    try:
        with sync.begin() as c:
            c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(setup.org_id)})
            back = c.execute(
                text("SELECT pen, apaar_id, search_text FROM student WHERE id = :s"),
                {"s": k["id"]},
            ).one()
            assert (back[0], back[1]) == (PEN, APAAR)
            assert back[2].endswith(PEN)
            # A pupil saved the old way, and a certificate copy with the plain numbers.
            c.execute(
                text(
                    "UPDATE student SET pen = '98765432101', apaar_id = '987654321098', "
                    "search_text = search_text || ' 98765432101' WHERE id = :s"
                ),
                {"s": other["id"]},
            )
            c.execute(
                text(
                    "INSERT INTO transfer_certificate (id, org_id, school_id, student_id, "
                    "serial_number, copy, issued_on, status, fields, created_at, updated_at) "
                    "VALUES (:id, :o, :sc, :s, 'OLD/1', 0, current_date, 'issued', "
                    "CAST(:f AS jsonb), now(), now())"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "o": str(setup.org_id),
                    "sc": str(setup.jaipur),
                    "s": other["id"],
                    "f": json.dumps({"pen": "98765432101", "apaar_id": "987654321098"}),
                },
            )
    finally:
        sync.dispose()
    command.upgrade(cfg, "head")

    [row] = await _sql(
        setup.org_id,
        "SELECT pen_enc, pen_index, apaar_enc, apaar_index, search_text FROM student WHERE id = :s",
        s=other["id"],
    )
    assert decrypt_field(row[0]) == "98765432101"
    assert decrypt_field(row[2]) == "987654321098"
    assert row[1] == blind_index("98765432101", "pen")
    assert row[3] == blind_index("987654321098", "apaar")
    assert "98765432101" not in row[4]
    [(fields,)] = await _sql(
        setup.org_id,
        "SELECT fields FROM transfer_certificate WHERE student_id = :s",
        s=other["id"],
    )
    assert "98765432101" not in json.dumps(fields)
    assert decrypt_field(fields["pen_enc"]) == "98765432101"
    # Found again through the index, and shown in full to the office.
    listed = (await client.get(f"{P}/students", headers=owner, params={"q": "98765432101"})).json()
    assert [s["id"] for s in listed["items"]] == [other["id"]]
    shown = (await client.get(f"{P}/students/{k['id']}", headers=owner)).json()
    assert (shown["pen"], shown["apaar_id"]) == (PEN, APAAR)
