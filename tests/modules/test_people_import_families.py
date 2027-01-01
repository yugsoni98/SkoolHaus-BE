"""Import and admission: guardians matched on phone, name and relation; extra columns; and a
downloaded list brought back to update the same pupils."""

import csv
import io
from typing import Any

import pytest
from httpx import AsyncClient

from app.modules.identity.normalise import normalise_phone
from app.modules.people.guardians import name_key
from tests.admissions_helpers import AD, open_cycle
from tests.identity_helpers import random_phone
from tests.people_helpers import A, P, school_year


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


def _csv(rows: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


def _row(**kw: str) -> dict[str, str]:
    return {
        "admission_number": "",
        "first_name": "Isha",
        "last_name": "Patel",
        "birth_date": "12-03-2014",
        "gender": "F",
        "class": "6",
        "section": "A",
        "roll_number": "",
        "father_name": "",
        "father_phone": "",
        "mother_name": "",
        "mother_phone": "",
        "guardian_name": "",
        "guardian_phone": "",
        **kw,
    }


async def _import(
    client: AsyncClient, h: dict[str, str], year_id: str, text: str, save: bool
) -> dict[str, Any]:
    r = await client.post(
        f"{P}/import",
        headers=h,
        params={"year_id": year_id, "check_only": "false" if save else "true"},
        content=text,
    )
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def _student(client: AsyncClient, h: dict[str, str], q: str) -> dict[str, Any]:
    items = (await client.get(f"{P}/students", headers=h, params={"q": q})).json()["items"]
    assert len(items) == 1, items
    found: dict[str, Any] = items[0]
    return found


def test_names_compare_without_case_dots_or_titles() -> None:
    assert name_key("Shri. Nikhil", "PATEL") == name_key("nikhil", "patel")
    assert name_key("Smt Pooja", None) == "pooja"
    assert name_key("Nikhil", "Patel") != name_key("Pooja", "Patel")


async def test_father_and_mother_on_one_phone_import(client: AsyncClient) -> None:
    """Reproduces the 409 people.guardian_linked: the mother was found by the father's phone
    and linked a second time, so the whole file rolled back after the check passed."""
    _setup, owner, year, _ = await school_year(client)
    home = random_phone()
    text = _csv(
        [
            _row(
                admission_number="F/1",
                father_name="Nikhil Patel",
                father_phone=home,
                mother_name="Pooja Patel",
                mother_phone=home,
                guardian_name="Nikhil Patel",  # the same father again
                guardian_phone=home,
            )
        ]
    )
    checked = await _import(client, owner, year["id"], text, save=False)
    assert (checked["valid_rows"], checked["error_count"]) == (1, 0)
    saved = await _import(client, owner, year["id"], text, save=True)
    assert (saved["saved"], saved["flags"]) == (1, 0), saved
    isha = await _student(client, owner, "isha")
    links = (await client.get(f"{P}/students/{isha['id']}/guardians", headers=owner)).json()
    assert sorted((g["relation"], g["first_name"]) for g in links["items"]) == [
        ("father", "Nikhil"),
        ("mother", "Pooja"),
    ]
    assert {g["phones"][0] for g in links["items"]} == {normalise_phone(home)}


async def test_a_mistyped_phone_does_not_join_another_family(client: AsyncClient) -> None:
    setup, owner, year, _ = await school_year(client)
    phone = random_phone()
    first = _csv([_row(admission_number="M/1", father_name="Nikhil Patel", father_phone=phone)])
    await _import(client, owner, year["id"], first, save=True)
    # Another family's father, with Nikhil's number typed by mistake.
    second = _csv(
        [
            _row(
                admission_number="M/2",
                first_name="Kabir",
                last_name="Kumar",
                birth_date="01-01-2014",
                gender="M",
                father_name="Ramesh Kumar",
                father_phone=phone,
            )
        ]
    )
    saved = await _import(client, owner, year["id"], second, save=True)
    assert saved["flags"] == 1
    kabir = await _student(client, owner, "kabir")
    sibs = (await client.get(f"{P}/students/{kabir['id']}/siblings", headers=owner)).json()
    assert sibs["items"] == []  # not linked to Isha's father
    flags = (
        await client.get(
            f"{P}/guardian-flags", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"]
    assert len(flags) == 1
    f = flags[0]
    assert (f["reason"], f["source"], f["status"]) == ("other_name", "import", "open")
    assert (f["guardian"]["name"], f["other"]["name"]) == ("Ramesh Kumar", "Nikhil Patel")
    assert f["student"]["id"] == kabir["id"]
    done = await client.post(
        f"{P}/guardian-flags/{f['id']}/resolve", headers=owner, json={"action": "separate"}
    )
    assert done.json()["status"] == "separate"
    again = await client.post(
        f"{P}/guardian-flags/{f['id']}/resolve", headers=owner, json={"action": "merge"}
    )
    assert again.json()["error"]["code"] == "people.flag_closed"
    events = (
        await client.get(
            "/api/v1/audit/events",
            headers=owner,
            params={"action": "people.guardian_flag.resolved"},
        )
    ).json()
    assert len(events["items"]) == 1


async def test_staff_merge_a_flagged_guardian(client: AsyncClient) -> None:
    setup, owner, year, _ = await school_year(client)
    phone = random_phone()
    await _import(
        client,
        owner,
        year["id"],
        _csv([_row(admission_number="G/1", father_name="Nikhil Patel", father_phone=phone)]),
        save=True,
    )
    # The same father, written with his middle name on the sibling's row.
    await _import(
        client,
        owner,
        year["id"],
        _csv(
            [
                _row(
                    admission_number="G/2",
                    first_name="Om",
                    birth_date="2013-07-01",
                    gender="M",
                    father_name="Nikhil Kumar Patel",
                    father_phone=phone,
                )
            ]
        ),
        save=True,
    )
    flag = (
        await client.get(
            f"{P}/guardian-flags", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"][0]
    merged = await client.post(
        f"{P}/guardian-flags/{flag['id']}/resolve", headers=owner, json={"action": "merge"}
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["status"] == "merged"
    om = await _student(client, owner, "om")
    sibs = (await client.get(f"{P}/students/{om['id']}/siblings", headers=owner)).json()
    assert [s["name"] for s in sibs["items"]] == ["Isha Patel"]
    links = (await client.get(f"{P}/students/{om['id']}/guardians", headers=owner)).json()
    assert [g["first_name"] for g in links["items"]] == ["Nikhil"]
    assert (
        await client.get(
            f"{P}/guardian-flags", headers=owner, params={"school_id": str(setup.jaipur)}
        )
    ).json()["items"] == []


async def test_admission_with_one_phone_for_both_parents(client: AsyncClient) -> None:
    _setup, owner, _, secs, cycle = await open_cycle(
        client, seats=[{"grade_level": "1", "total_seats": 40}]
    )
    home = random_phone()
    r = await client.post(
        f"{AD}/applications",
        headers=owner,
        json={
            "cycle_id": cycle["id"],
            "grade_level": "1",
            "pool": "general",
            "child": {
                "first_name": "Anya",
                "last_name": "Gupta",
                "birth_date": "2019-01-15",
                "gender": "female",
            },
            "guardians": [
                {"relation": "mother", "first_name": "Ritu", "phone": home},
                {"relation": "father", "first_name": "Raj", "phone": home},
            ],
        },
    )
    app = r.json()
    for to in ("verified", "offered", "accepted"):
        await client.post(f"{AD}/applications/{app['id']}/status", headers=owner, json={"to": to})
    done = await client.post(
        f"{AD}/applications/{app['id']}/enrol",
        headers=owner,
        json={"section_id": secs["Class 1 A"]["id"]},
    )
    assert done.status_code == 200, done.text
    links = (
        await client.get(f"{P}/students/{done.json()['student_id']}/guardians", headers=owner)
    ).json()["items"]
    assert sorted((g["relation"], g["first_name"]) for g in links) == [
        ("father", "Raj"),
        ("mother", "Ritu"),
    ]


async def test_an_extra_column_is_left_out_not_a_crash(client: AsyncClient) -> None:
    _setup, owner, year, _ = await school_year(client)
    text = (
        "first_name,last_name,birth_date,gender,class,section\n"
        "Isha,Patel,12-03-2014,F,6,A,extra note,another\n"
        "Om,Patel,2013-07-01,M,6,A\n"
    )
    checked = await _import(client, owner, year["id"], text, save=False)
    assert (checked["valid_rows"], checked["error_count"]) == (2, 0)
    saved = await _import(client, owner, year["id"], text, save=True)
    assert saved["saved"] == 2


async def test_download_correct_and_bring_back(client: AsyncClient) -> None:
    _setup, owner, year, _ = await school_year(client, grades=("pp1", "1"))
    phone = random_phone()
    first = _csv(
        [
            _row(
                admission_number="R/1",
                first_name="Tara",
                last_name="Sen",
                birth_date="2021-02-02",
                **{"class": "Nursery"},  # by name
                father_name="Amit Sen",
                father_phone=phone,
            ),
            _row(
                admission_number="R/2",
                first_name="Dev",
                last_name="Rao",
                birth_date="2019-05-05",
                gender="M",
                **{"class": "1"},
                roll_number="4",
            ),
        ]
    )
    assert (await _import(client, owner, year["id"], first, save=True))["added"] == 2
    out = await client.get(
        f"{P}/exports/students", headers=owner, params={"year_id": year["id"], "format": "csv"}
    )
    rows = list(csv.DictReader(io.StringIO(out.content.decode("utf-8-sig"))))
    tara = next(r for r in rows if r["admission_number"] == "R/1")
    dev = next(r for r in rows if r["admission_number"] == "R/2")
    assert tara["class"] == "pp1"  # the grade code, which imports too
    # Correct the file: Tara's surname and section, a roll number and RTE; Dev has left;
    # and one new pupil.
    tara.update(last_name="Sengupta", section="B", roll_number="7", rte="yes")
    dev.update(status="left")
    new = {k: "" for k in rows[0]} | {
        "first_name": "Zoya",
        "birth_date": "2021-09-09",
        "gender": "F",
        "class": "pp1",
        "section": "A",
    }
    text = _csv([tara, dev, new])
    checked = await _import(client, owner, year["id"], text, save=False)
    assert (checked["to_add"], checked["to_update"], checked["error_count"]) == (1, 2, 0), checked
    saved = await _import(client, owner, year["id"], text, save=True)
    assert (saved["added"], saved["updated"]) == (1, 2)
    t = await _student(client, owner, "tara")
    assert t["name"] == "Tara Sengupta"
    tree = (
        await client.get(f"{A}/structure", headers=owner, params={"year_id": year["id"]})
    ).json()
    nursery_b = next(
        s["id"]
        for c in tree["classes"]
        if c["grade_level"] == "pp1"
        for s in c["sections"]
        if s["name"] == "B"
    )
    assert (t["section_id"], t["roll_number"], t["rte"]) == (nursery_b, 7, True)
    links = (await client.get(f"{P}/students/{t['id']}/guardians", headers=owner)).json()
    assert [g["first_name"] for g in links["items"]] == ["Amit"]  # not linked twice
    assert (await _student(client, owner, "R/2"))["status"] == "left"
    assert (await _student(client, owner, "zoya"))["admission_number"]
    # A status the import can't change is reported at the check, not at the save.
    dev.update(status="enrolled")
    back = await _import(client, owner, year["id"], _csv([dev]), save=False)
    assert back["error_count"] == 1
    assert "status can only change" in back["errors"][0]["problems"][0]
