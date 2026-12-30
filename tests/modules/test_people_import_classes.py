"""The student import finds a class however a school writes it."""

import csv
import io
from typing import Any

import pytest
from httpx import AsyncClient
from openpyxl import Workbook

from app.modules.people.importer import class_key, section_key
from tests.people_helpers import P, school_year

HEAD = ["first_name", "last_name", "birth_date", "gender", "class", "section"]


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


@pytest.mark.parametrize(
    "raw",
    ["6", " 6 ", "06", "6.0", "Class 6", "class-6", "CLASS VI", "VI", "vi", "6th", "Std. 6",
     "Standard 6", "Grade 6", "Six", "sixth", "6\u00a0", "\ufeff6", "कक्षा 6"],
)  # fmt: skip
def test_class_spellings(raw: str) -> None:
    assert class_key(raw) == "6"


def test_pre_primary_and_sections() -> None:
    assert class_key("LKG") == class_key("Lower KG") == class_key("pp2") == "pp2"
    assert class_key("Nursery") == "pp1"
    assert class_key("UKG") == "pp3"
    assert class_key("XII") == class_key("12th") == "12"
    assert section_key(" a ") == section_key("Section A") == section_key("Sec. a") == "A"


def _csv(rows: list[list[str]]) -> str:
    out = io.StringIO()
    csv.writer(out).writerows([HEAD, *rows])
    return out.getvalue()


def _xlsx(rows: list[list[Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(HEAD)
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


async def test_a_register_written_by_hand_comes_in(client: AsyncClient) -> None:
    _setup, owner, year, _ = await school_year(client)
    q = {"year_id": year["id"]}
    body = _csv(
        [
            ["Isha", "Patel", "12-03-2014", "F", "Class VI", "a"],
            ["Om", "Patel", "01/07/2013", "M", "7th", "Section B"],
            ["Riya", "Shah", "02/02/2014", "F", "VI-A", ""],
            ["Kabir", "Jain", "03/03/2014", "M", "Std. 6", "B"],
        ]
    )
    r = (await client.post(f"{P}/import", headers=owner, params=q, content=body)).json()
    assert (r["valid_rows"], r["error_count"]) == (4, 0), r


async def test_excel_numbers_and_clear_errors(client: AsyncClient) -> None:
    _setup, owner, year, _ = await school_year(client)
    q = {"year_id": year["id"]}
    body = _xlsx(
        [
            ["Asha", "Verma", "2014-01-05", "F", 6, "A"],  # an Excel number
            ["Dev", "Verma", "2013-01-05", "M", 7.0, "b"],  # a number Excel saved as 7.0
            ["Zoya", "Khan", "2014-04-04", "F", 9, "A"],  # no class 9 here
            ["Neel", "Rao", "2014-04-05", "M", "6", "D"],  # no section D
        ]
    )
    r = (await client.post(f"{P}/import", headers=owner, params=q, content=body)).json()
    assert (r["valid_rows"], r["error_count"]) == (2, 2), r
    by_line = {e["line"]: " ".join(e["problems"]) for e in r["errors"]}
    assert "there is no class 9 in" in by_line[4]
    assert "Class 6" in by_line[4]
    assert "Class 7" in by_line[4]
    assert "has no section D; it has A, B" in by_line[5]
