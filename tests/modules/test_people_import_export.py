import csv
import io

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from tests.access_helpers import make_member, make_org_setup
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P, school_year

A = "/api/v1/academic"


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


def _csv(rows: list[dict[str, str]]) -> str:
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


async def test_import_checks_every_row_then_saves_all_or_none(client: AsyncClient) -> None:
    _setup, owner, year, _ = await school_year(client)
    shared = random_phone()
    rows = [
        {
            "admission_number": "OLD/101",
            "first_name": "Isha",
            "last_name": "Patel",
            "birth_date": "12-03-2014",
            "gender": "F",
            "class": "6",
            "section": "a",
            "roll_number": "1",
            "social_category": "OBC",
            "father_name": "Nikhil Patel",
            "father_phone": shared,
            "mother_name": "",
            "mother_phone": "",
        },
        {
            "admission_number": "OLD/102",
            "first_name": "Om",
            "last_name": "Patel",
            "birth_date": "2013-07-01",
            "gender": "M",
            "class": "7",
            "section": "B",
            "roll_number": "",
            "social_category": "",
            "father_name": "Nikhil Patel",
            "father_phone": shared,
            "mother_name": "Pooja Patel",
            "mother_phone": random_phone(),
        },
    ]
    bad = [
        *rows,
        {
            **rows[0],
            "admission_number": "OLD/101",
            "first_name": "Copy",
            "birth_date": "31-02-2014",
            "gender": "X",
            "class": "9",
            "section": "A",
            "father_phone": "12",
        },
    ]
    url = f"{P}/import"
    r = await client.post(
        url, headers=owner, params={"year_id": year["id"], "check_only": "false"}, content=_csv(bad)
    )
    body = r.json()
    assert body["saved"] == 0
    assert body["error_count"] == 1
    problems = body["errors"][0]["problems"]
    assert body["errors"][0]["line"] == 4
    assert any("admission number OLD/101" in p for p in problems)
    assert any("birth_date" in p for p in problems)
    assert any("no class 9" in p for p in problems)
    listed = (await client.get(f"{P}/students", headers=owner)).json()["items"]
    assert listed == []  # nothing saved
    checked = (
        await client.post(url, headers=owner, params={"year_id": year["id"]}, content=_csv(rows))
    ).json()
    assert (checked["saved"], checked["valid_rows"]) == (0, 2)
    saved = (
        await client.post(
            url,
            headers=owner,
            params={"year_id": year["id"], "check_only": "false"},
            content=_csv(rows),
        )
    ).json()
    assert saved["saved"] == 2
    isha = (await client.get(f"{P}/students", headers=owner, params={"q": "isha"})).json()
    sid = isha["items"][0]["id"]
    sibs = (await client.get(f"{P}/students/{sid}/siblings", headers=owner)).json()["items"]
    assert [s["name"] for s in sibs] == ["Om Patel"]  # one father record shared
    again = (
        await client.post(url, headers=owner, params={"year_id": year["id"]}, content=_csv(rows))
    ).json()
    # The same file again updates the two pupils instead of refusing them.
    assert (again["error_count"], again["to_add"], again["to_update"]) == (0, 0, 2)


async def test_udise_export_codes_and_aadhaar_rules(client: AsyncClient) -> None:
    setup, owner, year, secs = await school_year(client)
    r = await client.post(
        f"{P}/students",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "first_name": "Isha",
            "last_name": "Patel",
            "birth_date": "2014-03-12",
            "gender": "female",
            "social_category": "obc",
            "minority": "jain",
            "cwsn": False,
            "enrolment": {
                "section_id": secs["Class 6 A"]["id"],
                "rte": True,
                "previous_status": "other_school",
            },
        },
    )
    sid = r.json()["id"]
    await client.post(
        f"{P}/students/{sid}/identity",
        headers=owner,
        json={"aadhaar": "234567890124", "pen": "12345678901"},
    )
    plain = (
        await client.post(f"{P}/exports/udise", headers=owner, params={"year_id": year["id"]})
    ).json()
    assert plain["rows"] == 1
    data = (await client.get(plain["url"])).content.decode("utf-8-sig")
    row = next(csv.DictReader(io.StringIO(data)))
    assert row["student_name"] == "ISHA PATEL"
    assert (row["gender"], row["social_category"], row["minority_group"]) == ("2", "4", "6")
    assert (row["rte_12_1_c"], row["previous_year_status"], row["cwsn"]) == ("1", "2", "2")
    assert row["date_of_birth"] == "12/03/2014"
    assert row["aadhaar"] == ""
    assert row["pen"] == "12345678901"
    full = (
        await client.post(
            f"{P}/exports/udise",
            headers=owner,
            params={"year_id": year["id"], "include_aadhaar": "true"},
        )
    ).json()
    row = next(
        csv.DictReader(io.StringIO((await client.get(full["url"])).content.decode("utf-8-sig")))
    )
    assert row["aadhaar"] == "234567890124"
    principal = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "principal", "schools", [setup.jaipur])
        )
    )
    assert (
        await client.post(
            f"{P}/exports/udise",
            headers=principal,
            params={"year_id": year["id"], "include_aadhaar": "true"},
        )
    ).status_code == 403


@pytest.mark.usefixtures("app")
async def test_new_roles_for_new_and_existing_organisations(client: AsyncClient) -> None:
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import apply_tenant
    from app.modules.access.models import Role
    from app.modules.access.service import upgrade_templates

    setup = await make_org_setup()
    assert {"admission_officer", "hr"} <= set(setup.roles)
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(text("DELETE FROM role WHERE template_key IN ('admission_officer', 'hr')"))
        await db.execute(text("UPDATE role SET template_version = 2"))
    async with unit_of_work() as db:
        await upgrade_templates(db)
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        keys = set((await db.execute(select(Role.template_key))).scalars())
    assert {"admission_officer", "hr"} <= keys
    async with unit_of_work() as db:
        assert await upgrade_templates(db) == 0
