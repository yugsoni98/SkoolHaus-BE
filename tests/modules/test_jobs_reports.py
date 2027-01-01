"""Files and fills as background jobs: the attendance month register and UDISE+ days, the
audit log download, the fee reports and the calendar import. Each answers as its route
does, only the starter can follow it or download its file, and it is audited as before."""

import io
from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from openpyxl import load_workbook

from app.core.clock import school_today
from tests.attendance_helpers import T, att_school, last_weekday, mark
from tests.fees_helpers import F, fee_school, kid, staff
from tests.jobs_helpers import (
    actions,
    actor_of,
    cannot_follow,
    download,
    files_left,
    finish,
    started,
)

A = "/api/v1/academic"


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


async def test_month_register_and_udise_days_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, _, sec, kids, th = await att_school(client, pupils=2)
    day = last_weekday()
    assert (await mark(client, th, sec, day, {kids[1]["id"]: "A"})).status_code == 200
    month = day.strftime("%Y-%m")
    job = await started(
        await client.get(
            f"{T}/sections/{sec}/register",
            headers=th,
            params={"month": month, "background": "true"},
        ),
        "attendance.register",
    )
    await cannot_follow(client, setup, job["id"])
    done = await finish(client, setup.org_id, th, job["id"])
    assert done["result"]["rows"] == 2
    ws = load_workbook(io.BytesIO(await download(client, done))).worksheets[0]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    assert rows[0][:3] == ["Roll no.", "Admission no.", "Student"]
    assert sorted(r[3] for r in rows[1:]) == ["A", "P"]
    assert await actions(setup.org_id, "download.attendance.register") == [
        "download.attendance.register"
    ]
    desk = await staff(setup, "accountant")
    no_right = await client.get(
        f"{T}/sections/{sec}/register", headers=desk, params={"month": month, "background": "1"}
    )
    assert no_right.status_code in (403, 404)
    # A bad month is refused at once, before anything is queued.
    bad = await client.get(
        f"{T}/sections/{sec}/register", headers=th, params={"month": "2026-13", "background": "1"}
    )
    assert bad.json()["error"]["code"] == "attendance.month"

    # Filling days for UDISE+: the class teacher may not, the owner may.
    no = await client.post(
        f"{T}/years/{year['id']}/udise-days", headers=th, params={"background": "true"}
    )
    assert no.status_code in (403, 404)
    fill = await started(
        await client.post(
            f"{T}/years/{year['id']}/udise-days", headers=owner, params={"background": "true"}
        ),
        "attendance.udise_days",
    )
    await cannot_follow(client, setup, fill["id"])
    done = await finish(client, setup.org_id, owner, fill["id"])
    assert done["result"] == {"students": 2}
    assert done["file_url"] is None
    assert await actor_of(setup.org_id, "attendance.udise_days.filled") == [setup.owner_id]


async def test_audit_log_download_in_the_background(client: AsyncClient) -> None:
    setup, owner, _year, _, _sec, _kids, th = await att_school(client, pupils=1)
    no = await client.get("/api/v1/audit/events/export", headers=th, params={"background": "true"})
    assert no.status_code == 403
    job = await started(
        await client.get(
            "/api/v1/audit/events/export",
            headers=owner,
            params={"action_prefix": "people.", "background": "true"},
        ),
        "audit.export",
    )
    await cannot_follow(client, setup, job["id"])
    done = await finish(client, setup.org_id, owner, job["id"])
    body = (await download(client, done)).decode("utf-8-sig")
    lines = body.strip().splitlines()
    assert lines[0].startswith("When (UTC),Seq,Who")
    assert len(lines) - 1 == done["result"]["rows"] > 0
    assert all(",people." in ln for ln in lines[1:])
    assert done["result"]["cut_at_limit"] is False
    assert await actor_of(setup.org_id, "download.audit.events") == [setup.owner_id]


async def test_fee_reports_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    school = str(setup.jaipur)
    today = school_today()
    desk = await staff(setup, "accountant")
    cases = [
        ("/reports/day-book", {"school_id": school}, "day-book-"),
        (
            "/reports/collection",
            {
                "school_id": school,
                "start": (today - timedelta(days=30)).isoformat(),
                "end": today.isoformat(),
            },
            "collection-",
        ),
        ("/reports/defaulters", {"school_id": school}, "defaulters-"),
        ("/reports/rte-claim", {"year_id": year["id"]}, "rte-claim-"),
    ]
    for path, params, name in cases:
        now = await client.get(f"{F}{path}", headers=desk, params=params)
        assert now.status_code == 200, now.text
        job = await started(
            await client.get(f"{F}{path}", headers=desk, params={**params, "background": "1"}),
            "fees.report",
        )
        await cannot_follow(client, setup, job["id"])
        done = await finish(client, setup.org_id, desk, job["id"])
        assert done["result"]["file_name"].startswith(name), done
        # The file is the one the request gives.
        assert (await download(client, done)) == now.content
    kinds = await actions(setup.org_id, "download.fees.%")
    assert kinds.count("download.fees.day_book") == 2
    assert kinds.count("download.fees.rte_claim") == 2
    # Someone without the reports right can't start one.
    teacher = await staff(setup, "class_teacher")
    r = await client.get(
        f"{F}/reports/day-book", headers=teacher, params={"school_id": school, "background": "1"}
    )
    assert r.status_code == 403


async def test_calendar_import_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, _, _sec, _kids, th = await att_school(client, pupils=1)
    start = date.fromisoformat(year["start_date"]) + timedelta(days=10)
    rows = "\n".join(
        f"{(start + timedelta(days=i)).isoformat()},,holiday,Holiday {i}" for i in range(5)
    )
    body = {"year_id": year["id"], "csv": "start_date,end_date,kind,title_en\n" + rows}
    no = await client.post(
        f"{A}/calendar/import", headers=th, json=body, params={"background": "true"}
    )
    assert no.status_code in (403, 404)
    check = await started(
        await client.post(
            f"{A}/calendar/import", headers=owner, json=body, params={"background": "true"}
        ),
        "academic.calendar.import",
    )
    await cannot_follow(client, setup, check["id"])
    done = await finish(client, setup.org_id, owner, check["id"])
    assert done["result"] == {"rows": 5, "valid": 5, "errors": [], "saved": 0, "dry_run": True}
    assert await files_left(setup.org_id) == 0
    save = await started(
        await client.post(
            f"{A}/calendar/import",
            headers=owner,
            json={**body, "dry_run": False},
            params={"background": "true"},
        ),
        "academic.calendar.import",
    )
    done = await finish(client, setup.org_id, owner, save["id"])
    assert done["result"]["saved"] == 5, done
    assert await files_left(setup.org_id) == 0
    entries = await client.get(
        f"{A}/calendar/entries", headers=owner, params={"year_id": year["id"]}
    )
    assert len([e for e in entries.json() if e["kind"] == "holiday"]) >= 5
