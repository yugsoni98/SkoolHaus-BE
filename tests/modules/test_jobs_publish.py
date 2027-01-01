"""Publishing and exam files as background jobs: exam results (and the results notice to
families that follows), notices, timetables, the board file and a section's report cards
in one zip. Each answers as its route does and only the starter can follow it."""

import io
import zipfile
from typing import Any

import pytest
from httpx import AsyncClient

from app.modules.comms.adapters import FAKE
from tests.attendance_helpers import att_school
from tests.comms_helpers import C, comms_on, run_events
from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.fees_helpers import staff
from tests.jobs_helpers import actions, actor_of, cannot_follow, download, finish, started
from tests.modules.test_comms_notices import _parent
from tests.modules.test_timetable import TT, tt_school


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))


async def _worked_out(client: AsyncClient, s: Any) -> str:
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    comp = {c["code"]: c["id"] for c in p["components"]}
    for subj in s.subjects:
        for code, m in (("TH", 60), ("IA", 15)):
            sh = await fill(client, s.owner, s, comp[code], subj, [m] * len(s.kids))
            r = await client.post(f"{X}/sheets/{sh['id']}/approve", headers=s.class_teacher)
            assert r.status_code == 200, r.text
    r = await client.post(f"{X}/plans/{p['id']}/compute", headers=s.owner, json={})
    assert r.status_code == 200, r.text
    return str(p["id"])


async def test_results_publish_in_the_background_tells_families(client: AsyncClient) -> None:
    FAKE.sent.clear()
    s = await exam_school(client, 2)
    await comms_on(client, s.owner, s.setup)
    parent = await _parent(client, s.owner, s.setup, s.kids[0])
    plan_id = await _worked_out(client, s)
    # Someone who may not publish can't start it.
    r = await client.post(
        f"{X}/plans/{plan_id}/publish", headers=s.teacher, params={"background": "true"}
    )
    assert r.status_code == 403
    job = await started(
        await client.post(
            f"{X}/plans/{plan_id}/publish", headers=s.owner, params={"background": "true"}
        ),
        "exams.publish",
    )
    await cannot_follow(client, s.setup, job["id"])
    # Nothing is published until the worker runs the job.
    assert (await client.get("/api/v1/me/notices", headers=parent)).json()["unread"] == 0
    done = await finish(client, s.setup.org_id, s.owner, job["id"])
    assert done["result"] == {"published": 2}, done
    assert await actor_of(s.setup.org_id, "exams.results.published") == [s.setup.owner_id]
    # The results notice fans out from the job's event, as it does from the route.
    assert await run_events(s.setup.org_id, "exams.results.published") == 1
    mine = (await client.get("/api/v1/me/notices", headers=parent)).json()
    assert mine["unread"] == 1
    assert mine["items"][0]["audience"] == "results"

    # Published twice: the job fails and says why.
    again = await started(
        await client.post(
            f"{X}/plans/{plan_id}/publish", headers=s.owner, params={"background": "true"}
        ),
        "exams.publish",
    )
    failed = await finish(client, s.setup.org_id, s.owner, again["id"])
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "exams.already_published"


async def test_board_file_and_report_cards_in_the_background(client: AsyncClient) -> None:
    s = await exam_school(client, 3)
    plan_id = await _worked_out(client, s)
    job = await started(
        await client.get(
            f"{X}/plans/{plan_id}/export",
            headers=s.owner,
            params={"board": "cbse", "background": "true"},
        ),
        "exams.export",
    )
    await cannot_follow(client, s.setup, job["id"])
    done = await finish(client, s.setup.org_id, s.owner, job["id"])
    assert done["result"]["file_name"] == "marks-cbse.csv"
    body = (await download(client, done)).decode("utf-8-sig")
    assert body.count("\n") == done["result"]["rows"] + 1
    assert await actions(s.setup.org_id, "download.exams.board_export") == [
        "download.exams.board_export"
    ]

    url = f"{X}/plans/{plan_id}/report-cards"
    # Someone without exam access can't start it.
    desk = await staff(s.setup, "accountant")
    r = await client.post(url, headers=desk, params={"section_id": s.sec, "background": "1"})
    assert r.status_code == 403
    cards = await started(
        await client.post(url, headers=s.owner, params={"section_id": s.sec, "background": "1"}),
        "exams.report_cards",
    )
    await cannot_follow(client, s.setup, cards["id"])
    done = await finish(client, s.setup.org_id, s.owner, cards["id"])
    assert done["result"]["cards"] == 3
    with zipfile.ZipFile(io.BytesIO(await download(client, done))) as z:
        names = z.namelist()
        assert len(names) == 3
        assert all(z.read(n).startswith(b"%PDF-") for n in names)
    numbers = {k["admission_number"].replace("/", "-") for k in s.kids}
    assert {n.removesuffix(".pdf") for n in names} == numbers
    assert await actions(s.setup.org_id, "download.exams.report_cards") == [
        "download.exams.report_cards"
    ]
    # In the request it still comes at once for a small section.
    now = await client.post(url, headers=s.owner, params={"section_id": s.sec})
    assert now.status_code == 200
    assert now.headers["content-type"] == "application/zip"


async def test_notice_publish_in_the_background(client: AsyncClient) -> None:
    FAKE.sent.clear()
    setup, owner, _, _secs, sec, kids, th = await att_school(client, pupils=2)
    await comms_on(client, owner, setup)
    await _parent(client, owner, setup, kids[0])
    n = await client.post(
        f"{C}/notices",
        headers=th,
        json={
            "school_id": str(setup.jaipur),
            "title": {"en": "Picnic"},
            "body": {"en": "Bring lunch."},
            "audience": "sections",
            "section_ids": [sec],
        },
    )
    job = await started(
        await client.post(
            f"{C}/notices/{n.json()['id']}/publish", headers=th, params={"background": "true"}
        ),
        "comms.notice.publish",
    )
    await cannot_follow(client, setup, job["id"])
    done = await finish(client, setup.org_id, th, job["id"])
    assert done["status"] == "done", done
    assert done["result"]["reached"] == 1
    assert done["result"]["status"] == "published"
    assert "comms.notice.published" in await actions(setup.org_id, "comms.notice.%")


async def test_timetable_publish_in_the_background(client: AsyncClient) -> None:
    setup, owner, year, _secs, _teachers, _subjects = await tt_school(client)
    tt = (
        await client.post(
            f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 1"}
        )
    ).json()
    await client.post(f"{TT}/timetables/{tt['id']}/generate", headers=owner)
    job = await started(
        await client.post(
            f"{TT}/timetables/{tt['id']}/publish", headers=owner, params={"background": "true"}
        ),
        "timetable.publish",
    )
    await cannot_follow(client, setup, job["id"])
    assert (await client.get(f"{TT}/timetables/{tt['id']}", headers=owner)).json()[
        "status"
    ] == "draft"
    done = await finish(client, setup.org_id, owner, job["id"])
    assert done["result"] == {"id": tt["id"], "status": "published"}
    assert await actor_of(setup.org_id, "timetable.published") == [setup.owner_id]


async def test_publishing_and_exam_files_need_their_rights_to_start(client: AsyncClient) -> None:
    s = await exam_school(client, 1)
    await comms_on(client, s.owner, s.setup)
    plan_id = await _worked_out(client, s)
    desk = await staff(s.setup, "accountant")
    r = await client.get(f"{X}/plans/{plan_id}/export", headers=desk, params={"background": "true"})
    assert r.status_code == 403
    n = await client.post(
        f"{C}/notices",
        headers=s.owner,
        json={
            "school_id": str(s.setup.jaipur),
            "title": {"en": "Picnic"},
            "body": {"en": "x"},
            "audience": "school",
        },
    )
    assert n.status_code == 201, n.text
    r = await client.post(
        f"{C}/notices/{n.json()['id']}/publish", headers=desk, params={"background": "true"}
    )
    assert r.status_code in (403, 404)
    assert await actions(s.setup.org_id, "job.%") == []


async def test_timetable_publish_needs_its_right_to_start(client: AsyncClient) -> None:
    setup, owner, year, _secs, _teachers, _subjects = await tt_school(client)
    tt = (
        await client.post(
            f"{TT}/timetables", headers=owner, json={"year_id": year["id"], "name": "Term 1"}
        )
    ).json()
    desk = await staff(setup, "accountant")
    r = await client.post(
        f"{TT}/timetables/{tt['id']}/publish", headers=desk, params={"background": "true"}
    )
    assert r.status_code in (403, 404)
    assert await actions(setup.org_id, "job.%") == []
