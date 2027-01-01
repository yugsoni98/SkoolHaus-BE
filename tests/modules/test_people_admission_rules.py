"""Admission rules that must hold under load and for old records: unique admission numbers,
seats that can't be overfilled, closed sections, Excel dates and clean refusals."""

import asyncio
import csv
import io
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from openpyxl import Workbook

from app.modules.people.importer import parse_date
from tests.academic_helpers import make_year
from tests.admissions_helpers import AD, apply, open_cycle
from tests.people_helpers import A, P, add_student, school_year

HEAD = ["first_name", "last_name", "birth_date", "gender", "class", "section"]


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


def _old_pupil(setup: Any, first: str, admitted: str, number: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "school_id": str(setup.jaipur),
        "first_name": first,
        "last_name": "Rao",
        "birth_date": "2009-05-10",
        "gender": "female",
        "admission_date": admitted,
    }
    if number:
        body["admission_number"] = number
    return body


async def test_generated_numbers_skip_numbers_already_on_record(client: AsyncClient) -> None:
    setup, owner, _, _ = await school_year(client)
    typed = await client.post(
        f"{P}/students", headers=owner, json=_old_pupil(setup, "Asha", "2015-06-01", "J1/2015/0001")
    )
    assert typed.status_code == 201, typed.text
    made = await client.post(
        f"{P}/students", headers=owner, json=_old_pupil(setup, "Bela", "2015-07-01")
    )
    assert made.status_code == 201, made.text
    assert made.json()["admission_number"] == "J1/2015/0002"


async def test_a_pattern_without_the_year_is_one_series(client: AsyncClient) -> None:
    setup, owner, _, _ = await school_year(client)
    r = await client.put(
        "/api/v1/platform/settings",
        headers=owner,
        json={
            "module": "people",
            "key": "admission_number_pattern",
            "value": "{short}-{seq:05d}",
            "school_id": str(setup.jaipur),
        },
    )
    assert r.status_code == 200, r.text
    numbers = []
    for first, admitted in (
        ("Asha", "2015-06-01"),
        ("Bela", "2016-06-01"),
        ("Chitra", "2015-09-01"),
    ):
        made = await client.post(
            f"{P}/students", headers=owner, json=_old_pupil(setup, first, admitted)
        )
        assert made.status_code == 201, made.text
        numbers.append(made.json()["admission_number"])
    assert numbers == ["J1-00001", "J1-00002", "J1-00003"]


async def test_two_admissions_at_once_cannot_overfill_a_section(client: AsyncClient) -> None:
    setup, owner, _, secs = await school_year(client)
    sid = secs["Class 6 A"]["id"]
    r = await client.patch(
        f"{A}/sections/{sid}", headers=owner, json={"normal_limit": 1, "hard_limit": 1}
    )
    assert r.status_code == 200, r.text
    bodies = [
        {
            "school_id": str(setup.jaipur),
            "first_name": name,
            "birth_date": "2014-05-10",
            "gender": "male",
            "admission_number": f"OLD/{name}",  # typed numbers: no number series to wait on
            "enrolment": {"section_id": sid},
        }
        for name in ("Aarav", "Vihaan")
    ]
    first, second = await asyncio.gather(
        *(client.post(f"{P}/students", headers=owner, json=b) for b in bodies)
    )
    assert sorted([first.status_code, second.status_code]) == [201, 409], (first.text, second.text)
    refused = first if first.status_code == 409 else second
    assert refused.json()["error"]["code"] == "people.section_full"
    placed = (await client.get(f"{P}/enrolments", headers=owner, params={"section_id": sid})).json()
    assert len(placed["items"]) == 1


async def test_two_offers_at_once_cannot_share_the_last_seat(client: AsyncClient) -> None:
    _setup, owner, _, _, cycle = await open_cycle(
        client,
        seats=[
            {
                "grade_level": "1",
                "total_seats": 1,
                "rte_seats": 0,
                "rte_reason": "The state fills RTE seats in another school this year",
            }
        ],
    )
    apps = [await apply(client, owner, cycle["id"], first=n) for n in ("Anya", "Bina")]
    for a in apps:
        r = await client.post(
            f"{AD}/applications/{a['id']}/status", headers=owner, json={"to": "verified"}
        )
        assert r.status_code == 200, r.text
    first, second = await asyncio.gather(
        *(
            client.post(
                f"{AD}/applications/{a['id']}/status", headers=owner, json={"to": "offered"}
            )
            for a in apps
        )
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409], (first.text, second.text)
    seats = (await client.get(f"{AD}/cycles/{cycle['id']}/seats", headers=owner)).json()
    plan = seats["items"][0] if isinstance(seats, dict) else seats[0]
    assert plan["general_filled"] == 1


async def test_closed_sections_take_no_one_and_the_import_check_says_so(
    client: AsyncClient,
) -> None:
    setup, owner, year, secs = await school_year(client)
    closed = secs["Class 6 B"]["id"]
    full = secs["Class 7 A"]["id"]
    await client.patch(f"{A}/sections/{closed}", headers=owner, json={"status": "closed"})
    await client.patch(
        f"{A}/sections/{full}", headers=owner, json={"normal_limit": 1, "hard_limit": 1}
    )
    await add_student(client, owner, setup.jaipur, full, "Sitting")
    refused = await client.post(
        f"{P}/students",
        headers=owner,
        json={
            "school_id": str(setup.jaipur),
            "first_name": "Late",
            "birth_date": "2014-05-10",
            "gender": "male",
            "enrolment": {"section_id": closed},
        },
    )
    assert refused.json()["error"]["code"] == "people.section_closed"
    out = io.StringIO()
    csv.writer(out).writerows(
        [
            HEAD,
            ["Isha", "Patel", "12-03-2014", "F", "6", "A"],
            ["Om", "Patel", "01-07-2014", "M", "6", "B"],
            ["Riya", "Shah", "02-02-2013", "F", "7", "A"],
        ]
    )
    q = {"year_id": year["id"], "check_only": "false"}
    r = (await client.post(f"{P}/import", headers=owner, params=q, content=out.getvalue())).json()
    assert r["saved"] == 0
    problems = {e["line"]: e["problems"] for e in r["errors"]}
    assert set(problems) == {3, 4}
    assert "Section B is closed to new pupils" in problems[3][0]
    assert "is full" in problems[4][0]


async def test_deleting_a_planning_class_with_pupils_is_refused_cleanly(
    client: AsyncClient,
) -> None:
    setup, owner, year, _ = await school_year(client)
    start = date.fromisoformat(str(year["end_date"])) + timedelta(days=1)
    nxt = await make_year(client, owner, setup.jaipur, start=start, board="cbse")
    await client.post(
        f"{A}/classes/preset",
        headers=owner,
        json={"year_id": nxt["id"], "from_grade": "7", "to_grade": "7", "sections": 2},
    )
    tree = (await client.get(f"{A}/structure", headers=owner, params={"year_id": nxt["id"]})).json()
    cls = tree["classes"][0]
    used, empty = cls["sections"][0]["id"], cls["sections"][1]["id"]
    kid = await add_student(client, owner, setup.jaipur, None, "Ravi")
    placed = await client.post(
        f"{P}/enrolments", headers=owner, json={"student_id": kid["id"], "section_id": used}
    )
    assert placed.status_code == 201, placed.text
    for url in (f"{A}/sections/{used}", f"{A}/classes/{cls['id']}"):
        r = await client.delete(url, headers=owner)
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "academic.in_use"
    assert (await client.delete(f"{A}/sections/{empty}", headers=owner)).status_code == 200


def test_excel_date_numbers_and_times_are_dates() -> None:
    assert parse_date("41769") == date(2014, 5, 10)
    assert parse_date("41769.0") == parse_date("41769.75") == date(2014, 5, 10)
    assert parse_date("2014-05-10T00:00:00") == parse_date("2014-05-10 10:30") == date(2014, 5, 10)
    assert parse_date("10/05/2014") == date(2014, 5, 10)
    for bad in ("12", "2014", "999999"):
        with pytest.raises(ValueError, match=r"not a date|isoformat"):
            parse_date(bad)


async def test_an_excel_sheet_with_number_dates_comes_in(client: AsyncClient) -> None:
    _setup, owner, year, _ = await school_year(client)
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append([*HEAD, "admission_date"])
    ws.append(["Asha", "Verma", 41769, "F", 6, "A", datetime(2024, 4, 1, 9, 30)])
    ws.append(["Dev", "Verma", datetime(2013, 1, 5), "M", 7, "B", 45383.0])
    raw = io.BytesIO()
    wb.save(raw)
    q = {"year_id": year["id"], "check_only": "false"}
    r = (await client.post(f"{P}/import", headers=owner, params=q, content=raw.getvalue())).json()
    assert (r["saved"], r["error_count"]) == (2, 0), r
    asha = (await client.get(f"{P}/students", headers=owner, params={"q": "asha"})).json()
    got = await client.get(f"{P}/students/{asha['items'][0]['id']}", headers=owner)
    assert (got.json()["birth_date"], got.json()["admission_date"]) == ("2014-05-10", "2024-04-01")
