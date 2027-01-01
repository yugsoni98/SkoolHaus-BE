"""People work as background jobs: the student import, the APAAR ID import and the
students, UDISE+ and APAAR files. Each answers as its route does, only the starter can
follow it or download its file, and it is audited as before."""

import io

import pytest
from httpx import AsyncClient
from openpyxl import load_workbook

from tests.access_helpers import make_member
from tests.attendance_helpers import att_school
from tests.identity_helpers import bearer, random_phone, token_for
from tests.jobs_helpers import (
    actions,
    actor_of,
    cannot_follow,
    download,
    files_left,
    finish,
    started,
)
from tests.people_helpers import P, school_year


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


def _sheet() -> str:
    return (
        "admission_number,first_name,last_name,birth_date,gender,class,section,roll_number,"
        "social_category,father_name,father_phone,mother_name,mother_phone\n"
        f"OLD/1,Isha,Patel,12-03-2014,F,6,A,1,,Nikhil Patel,{random_phone()},,\n"
        f"OLD/2,Om,Shah,2013-07-01,M,7,B,,,Raj Shah,{random_phone()},,\n"
    )


async def test_student_import_checks_and_saves_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, _ = await school_year(client)
    url = f"{P}/import"
    check = await started(
        await client.post(
            url,
            headers=owner,
            params={"year_id": year["id"], "background": "true"},
            content=_sheet(),
        ),
        "people.students.import",
    )
    # The file waits in storage for the job, and nothing is read until the worker runs.
    assert await files_left(setup.org_id) == 1
    await cannot_follow(client, setup, check["id"])
    done = await finish(client, setup.org_id, owner, check["id"])
    assert done["status"] == "done", done
    assert done["result"] == {
        "saved": 0,
        "valid_rows": 2,
        "to_add": 2,
        "to_update": 0,
        "errors": [],
        "error_count": 0,
    }
    assert done["file_url"] is None
    # The upload is removed once the job has ended.
    assert await files_left(setup.org_id) == 0

    save = await started(
        await client.post(
            url,
            headers=owner,
            params={"year_id": year["id"], "check_only": "false", "background": "true"},
            content=_sheet(),
        ),
        "people.students.import",
    )
    assert (await client.get(f"{P}/students", headers=owner)).json()["items"] == []
    done = await finish(client, setup.org_id, owner, save["id"])
    assert done["result"]["saved"] == 2, done
    listed = (await client.get(f"{P}/students", headers=owner)).json()["items"]
    assert sorted(s["name"] for s in listed) == ["Isha Patel", "Om Shah"]
    assert await files_left(setup.org_id) == 0
    assert await actions(setup.org_id, "job.%") == [
        "job.queued",
        "job.done",
        "job.queued",
        "job.done",
    ]
    # The pupils' audit rows name the person who started the import, not the worker.
    assert await actor_of(setup.org_id, "people.import.saved") == [setup.owner_id]


async def test_a_bad_import_sheet_fails_the_job_and_still_goes(client: AsyncClient) -> None:
    setup, owner, year, _ = await school_year(client)
    bad = _sheet().replace("12-03-2014", "31-02-2014")
    job = await started(
        await client.post(
            f"{P}/import",
            headers=owner,
            params={"year_id": year["id"], "check_only": "false", "background": "true"},
            content=bad,
        ),
        "people.students.import",
    )
    done = await finish(client, setup.org_id, owner, job["id"])
    assert done["status"] == "done"
    assert (done["result"]["saved"], done["result"]["error_count"]) == (0, 1)
    assert await files_left(setup.org_id) == 0


async def test_only_importers_start_an_import(client: AsyncClient) -> None:
    setup, _owner, year, _ = await school_year(client)
    teacher = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "accountant", "schools", [setup.jaipur])
        )
    )
    r = await client.post(
        f"{P}/import",
        headers=teacher,
        params={"year_id": year["id"], "background": "true"},
        content=_sheet(),
    )
    assert r.status_code == 403
    assert await files_left(setup.org_id) == 0


async def test_student_and_apaar_files_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    job = await started(
        await client.get(
            f"{P}/exports/students",
            headers=owner,
            params={"year_id": year["id"], "background": "true"},
        ),
        "people.students.export",
    )
    await cannot_follow(client, setup, job["id"])
    done = await finish(client, setup.org_id, owner, job["id"])
    assert done["result"]["rows"] == 2
    assert done["result"]["file_name"].endswith(".xlsx")
    assert "file_id" not in done["result"]
    ws = load_workbook(io.BytesIO(await download(client, done))).worksheets[0]
    assert len([r for r in ws.iter_rows(values_only=True)]) == 3
    assert await actions(setup.org_id, "people.students.exported") == ["people.students.exported"]
    assert await actor_of(setup.org_id, "people.students.exported") == [setup.owner_id]

    apaar = await started(
        await client.get(
            f"{P}/exports/apaar",
            headers=owner,
            params={"year_id": year["id"], "format": "csv", "background": "true"},
        ),
        "people.apaar.export",
    )
    done = await finish(client, setup.org_id, owner, apaar["id"])
    body = (await download(client, done)).decode("utf-8-sig")
    assert body.startswith("admission_number")
    assert kids[0]["admission_number"] in body
    assert await actions(setup.org_id, "people.export.apaar") == ["people.export.apaar"]

    # The old way, in the request, still gives the file at once.
    now = await client.get(f"{P}/exports/apaar", headers=owner, params={"year_id": year["id"]})
    assert now.status_code == 200
    assert now.headers["content-disposition"].endswith('.xlsx"')


async def test_apaar_id_import_in_the_background(client: AsyncClient) -> None:
    setup, owner, _year, _secs, _sec, kids, _th = await att_school(client, pupils=2)
    a, b = kids[0]["admission_number"], kids[1]["admission_number"]
    good = f"admission_number,apaar_id\n{a},123456789012\n{b},123456789013\n".encode()
    job = await started(
        await client.post(
            f"{P}/imports/apaar",
            headers=owner,
            params={"school_id": str(setup.jaipur), "check_only": "false", "background": "true"},
            content=good,
        ),
        "people.apaar.import",
    )
    await cannot_follow(client, setup, job["id"])
    done = await finish(client, setup.org_id, owner, job["id"])
    assert done["result"] == {"rows": 2, "problems": [], "saved": True}
    assert await files_left(setup.org_id) == 0
    # An unreadable file is refused at once, with nothing kept.
    r = await client.post(
        f"{P}/imports/apaar",
        headers=owner,
        params={"school_id": str(setup.jaipur), "background": "true"},
        content=b"PK\x03\x04not really a workbook",
    )
    assert r.status_code == 422
    assert await files_left(setup.org_id) == 0


async def test_udise_file_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, _secs, _sec, _kids, _th = await att_school(client, pupils=2)
    job = await started(
        await client.post(
            f"{P}/exports/udise",
            headers=owner,
            params={"year_id": year["id"], "background": "true"},
        ),
        "people.udise.export",
    )
    await cannot_follow(client, setup, job["id"])
    done = await finish(client, setup.org_id, owner, job["id"])
    assert done["result"]["rows"] == 2
    assert (await download(client, done)).decode("utf-8-sig").count("\n") >= 2
    assert await actions(setup.org_id, "people.export.udise") == ["people.export.udise"]
    # A teacher without the export right can't start it.
    teacher = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "accountant", "schools", [setup.jaipur])
        )
    )
    r = await client.post(
        f"{P}/exports/udise",
        headers=teacher,
        params={"year_id": year["id"], "background": "true"},
    )
    assert r.status_code == 403


async def test_a_failed_job_still_removes_its_upload(client: AsyncClient, tmp_path) -> None:  # type: ignore[no-untyped-def]
    import uuid

    from app.core.db.session import unit_of_work
    from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
    from app.core.jobs import files as job_files
    from app.core.jobs import service as jobs

    setup, owner, _year, _ = await school_year(client)
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        with tenant_scope(TenantContext(org_id=setup.org_id, user_id=setup.owner_id)):
            upload = await job_files.keep_upload(
                db, setup.org_id, setup.jaipur, b"a,b\n1,2\n", "x", setup.owner_id
            )
            job = await jobs.enqueue(
                db,
                "people.students.import",
                {"year_id": str(uuid.uuid4()), "check_only": True, "settings": {}, **upload},
                org_id=setup.org_id,
                account_id=setup.owner_id,
                school_id=setup.jaipur,
            )
    stored = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert len(stored) == 1
    done = await finish(client, setup.org_id, owner, str(job.id))
    assert done["status"] == "failed"
    assert done["error"]["code"] == "record.not_found"
    assert await files_left(setup.org_id) == 0
    # The stored bytes go too, once the job's end has committed.
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


async def test_a_job_link_opens_the_file_for_its_starter_only(client: AsyncClient) -> None:
    from app.core.files import storage

    setup, owner, year, _secs, _sec, _kids, _th = await att_school(client, pupils=1)
    job = await started(
        await client.get(
            f"{P}/exports/apaar",
            headers=owner,
            params={"year_id": year["id"], "background": "true"},
        ),
        "people.apaar.export",
    )
    done = await finish(client, setup.org_id, owner, job["id"])
    token = done["file_url"].split("t=", 1)[1]
    # The ticket names the starter's own account, and can't be changed to another file.
    _org, file_id, account = storage.check_token(token)
    assert account == setup.owner_id
    forged = token.replace(str(file_id), str(setup.jaipur))
    assert (await client.get(f"/api/v1/files/download?t={forged}")).status_code == 404
    await cannot_follow(client, setup, job["id"])


async def test_exports_and_apaar_import_need_their_rights_to_start(client: AsyncClient) -> None:
    from tests.fees_helpers import staff

    setup, _owner, year, _secs, _sec, _kids, _th = await att_school(client, pupils=1)
    desk = await staff(setup, "accountant")
    for r in (
        await client.get(
            f"{P}/exports/students", headers=desk, params={"year_id": year["id"], "background": 1}
        ),
        await client.get(
            f"{P}/exports/apaar", headers=desk, params={"year_id": year["id"], "background": 1}
        ),
        await client.post(
            f"{P}/imports/apaar",
            headers=desk,
            params={"school_id": str(setup.jaipur), "background": 1},
            content=b"admission_number,apaar_id\n",
        ),
    ):
        assert r.status_code in (403, 404), r.text
    assert await files_left(setup.org_id) == 0
    assert await actions(setup.org_id, "job.%") == []
