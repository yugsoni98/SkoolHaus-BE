"""Families and pupils hear when results are published; notices reach pupils with their own
login, can go by SMS or WhatsApp in test mode, refuse an empty audience, and a notice
published to nobody can be fixed and published again."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from app.modules.comms import sender
from app.modules.comms.adapters import FAKE
from tests.attendance_helpers import att_school
from tests.comms_helpers import C, comms_on, guardian, run_events
from tests.exams_helpers import X, exam_school, fill, plan_body
from tests.identity_helpers import random_phone
from tests.modules.test_comms_notices import _parent
from tests.modules.test_phase5 import _pupil_login


async def _template(client: AsyncClient, owner: Any, setup: Any, key: str, body: str) -> None:
    for ch, extra in (
        ("sms", {"dlt_template_id": "1107161234567890999", "sender": "CLSHIV"}),
        ("whatsapp", {"whatsapp_name": f"{key}_en"}),
    ):
        r = await client.put(
            f"{C}/templates",
            headers=owner,
            json={
                "school_id": str(setup.jaipur),
                "key": key,
                "channel": ch,
                "language": "en",
                "body": body,
                **extra,
            },
        )
        assert r.status_code == 200, r.text


async def _published(client: AsyncClient, s: Any) -> str:
    p = (await client.post(f"{X}/plans", headers=s.owner, json=plan_body(s))).json()
    comp = {c["code"]: c["id"] for c in p["components"]}
    for subj in s.subjects:
        for code, m in (("TH", 60), ("IA", 15)):
            sh = await fill(client, s.owner, s, comp[code], subj, [m] * len(s.kids))
            r = await client.post(f"{X}/sheets/{sh['id']}/approve", headers=s.class_teacher)
            assert r.status_code == 200, r.text
    u = f"{X}/plans/{p['id']}"
    assert (await client.post(f"{u}/compute", headers=s.owner, json={})).status_code == 200
    assert (await client.post(f"{u}/publish", headers=s.owner)).status_code == 200
    return str(p["id"])


async def test_publishing_results_tells_families_and_pupils(client: AsyncClient) -> None:
    FAKE.sent.clear()
    s = await exam_school(client, 2)
    await comms_on(client, s.owner, s.setup)
    await _template(
        client, s.owner, s.setup, "results_published", "{{school}}: {{student}} {{exam}}"
    )
    parent = await _parent(client, s.owner, s.setup, s.kids[0])
    await client.put(
        "/api/v1/me/push-devices",
        headers=parent,
        json={"platform": "android", "token": "fcm-token-results-1"},
    )
    pupil = await _pupil_login(s.setup.org_id, s.kids[0]["person_id"])
    # kid 1's mother has no app, only a phone
    await guardian(client, s.owner, s.kids[1], random_phone(), language="en")

    plan_id = await _published(client, s)
    assert await run_events(s.setup.org_id, "exams.results.published") == 1
    for who in (parent, pupil):
        mine = (await client.get("/api/v1/me/notices", headers=who)).json()
        assert mine["unread"] == 1
        assert mine["items"][0]["audience"] == "results"
        assert mine["items"][0]["title"]["en"] == "Results: Annual 2026-27"
    # an app push to the parent with the app; no SMS unless the school picks it
    assert [(m["channel"], m["to"]) for m in FAKE.sent] == [("push", "fcm-token-results-1")]
    log = (
        await client.get(
            f"{C}/messages",
            headers=s.owner,
            params={"school_id": str(s.setup.jaipur), "student_id": s.kids[1]["id"]},
        )
    ).json()["items"]
    assert [(m["key"], m["status"]) for m in log] == []  # not even tried
    # the office sees it among the notices, but can't change or re-send it
    office = (
        await client.get(f"{C}/notices", headers=s.owner, params={"school_id": str(s.setup.jaipur)})
    ).json()["items"]
    made = next(n for n in office if n["audience"] == "results")
    assert (
        await client.post(f"{C}/notices/{made['id']}/publish", headers=s.owner)
    ).status_code == 404

    # published again with SMS and WhatsApp picked: the mother without the app hears too
    u = f"{X}/plans/{plan_id}"
    await client.post(f"{u}/unpublish", headers=s.owner, json={"reason": "Recheck"})
    r = await client.put(
        f"{X}/settings",
        headers=s.owner,
        json={"school_id": str(s.setup.jaipur), "results_by_sms_whatsapp": True},
    )
    assert r.status_code == 200, r.text
    FAKE.sent.clear()
    assert (await client.post(f"{u}/publish", headers=s.owner)).status_code == 200
    assert await run_events(s.setup.org_id, "exams.results.published") == 1
    assert sorted(m["channel"] for m in FAKE.sent) == ["push", "whatsapp"]
    text = next(m for m in FAKE.sent if m["channel"] == "whatsapp")
    assert "Kid01" in text["text"]

    # a school that turns the notice off sends nothing
    await client.post(f"{u}/unpublish", headers=s.owner, json={"reason": "Again"})
    await client.put(
        f"{X}/settings",
        headers=s.owner,
        json={"school_id": str(s.setup.jaipur), "results_notice": False},
    )
    FAKE.sent.clear()
    await client.post(f"{u}/publish", headers=s.owner)
    await run_events(s.setup.org_id, "exams.results.published")
    assert FAKE.sent == []


def test_notices_by_sms_or_whatsapp_stay_in_test_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings

    assert sender.broadcast_held("notice", "sms", "msg91")
    assert sender.broadcast_held("results_published", "whatsapp", "meta")
    assert not sender.broadcast_held("notice", "sms", "test")
    assert not sender.broadcast_held("notice", "push", "fcm")
    assert not sender.broadcast_held("absence_alert", "sms", "msg91")
    monkeypatch.setattr(get_settings(), "comms_broadcast_live", True)
    assert not sender.broadcast_held("notice", "sms", "msg91")


async def _draft(client: AsyncClient, h: Any, setup: Any, **kw: Any) -> Any:
    return await client.post(
        f"{C}/notices",
        headers=h,
        json={
            "school_id": str(setup.jaipur),
            "title": {"en": "Sports day"},
            "body": {"en": "Wear whites."},
            **kw,
        },
    )


async def test_notices_reach_pupils_by_the_picked_channels(client: AsyncClient) -> None:
    FAKE.sent.clear()
    setup, owner, _, _secs, sec, kids, _th = await att_school(client, pupils=2)
    await comms_on(client, owner, setup)
    await _template(client, owner, setup, "notice", "{{school}}: {{title}}")
    p0 = await _parent(client, owner, setup, kids[0])
    await client.put(
        "/api/v1/me/push-devices", headers=p0, json={"platform": "ios", "token": "apns-token-abc-1"}
    )
    pupil = await _pupil_login(setup.org_id, kids[0]["person_id"])
    await guardian(client, owner, kids[1], random_phone(), language="en", whatsapp=False)

    # a class list can't be empty
    empty = await _draft(client, owner, setup, audience="classes", class_ids=[])
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "comms.notice_audience"
    assert (await _draft(client, owner, setup, audience="sections")).status_code == 422

    n = await _draft(
        client, owner, setup, audience="sections", section_ids=[sec], channels=["push", "sms"]
    )
    assert n.status_code == 201, n.text
    assert n.json()["channels"] == ["push", "sms"]
    pub = (await client.post(f"{C}/notices/{n.json()['id']}/publish", headers=owner)).json()
    # parent and pupil in the app; kid 1's mother, with no app, by SMS
    assert (pub["reached"], pub["by_text"]) == (2, 1)
    assert sorted(m["channel"] for m in FAKE.sent) == ["push", "sms"]
    mine = (await client.get("/api/v1/me/notices", headers=pupil)).json()
    assert mine["items"][0]["title"]["en"] == "Sports day"
    again = await client.post(f"{C}/notices/{n.json()['id']}/publish", headers=owner)
    assert again.json()["error"]["code"] == "comms.notice_published"
    fix = await client.patch(
        f"{C}/notices/{n.json()['id']}", headers=owner, json={"title": {"en": "Changed"}}
    )
    assert fix.json()["error"]["code"] == "comms.notice_published"

    # the default is the app only
    FAKE.sent.clear()
    plain = await _draft(client, owner, setup, audience="school")
    assert plain.json()["channels"] == ["push"]
    out = (await client.post(f"{C}/notices/{plain.json()['id']}/publish", headers=owner)).json()
    assert (out["reached"], out["by_text"]) == (2, 0)
    assert [m["channel"] for m in FAKE.sent] == ["push"]


async def test_a_notice_to_nobody_is_refused_and_can_be_fixed(client: AsyncClient) -> None:
    setup, owner, _, secs, sec, kids, th = await att_school(client, pupils=1)
    await comms_on(client, owner, setup)
    p0 = await _parent(client, owner, setup, kids[0])
    nobody = secs["Class 7 A"]["id"]
    n = await _draft(client, owner, setup, audience="sections", section_ids=[nobody])
    pub = await client.post(f"{C}/notices/{n.json()['id']}/publish", headers=owner)
    assert pub.status_code == 409
    assert pub.json()["error"]["code"] == "comms.notice_nobody"
    assert (await client.get("/api/v1/me/notices", headers=p0)).json()["items"] == []

    # one published to nobody before these checks: its audience is fixed and it goes out
    from app.core.db.session import unit_of_work
    from app.core.db.tenant import TenantContext, tenant_scope
    from app.modules.comms.models import Notice

    with tenant_scope(TenantContext(org_id=setup.org_id)):
        async with unit_of_work() as db:
            await db.execute(
                update(Notice)
                .where(Notice.id == uuid.UUID(n.json()["id"]))
                .values(status="published")
            )
    fixed = await client.patch(
        f"{C}/notices/{n.json()['id']}", headers=owner, json={"section_ids": [sec]}
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["status"] == "draft"
    again = await client.post(f"{C}/notices/{n.json()['id']}/publish", headers=owner)
    assert again.json()["reached"] == 1
    assert (await client.get("/api/v1/me/notices", headers=p0)).json()["unread"] == 1
    ev = await client.get(
        "/api/v1/audit/events",
        headers=owner,
        params={"target_type": "notice", "target_id": n.json()["id"]},
    )
    assert "comms.notice.changed" in {e["action"] for e in ev.json()["items"]}
    # a class teacher can't widen a notice beyond their own sections
    wide = await client.patch(
        f"{C}/notices/{n.json()['id']}", headers=th, json={"audience": "school"}
    )
    assert wide.status_code in (404, 409)
