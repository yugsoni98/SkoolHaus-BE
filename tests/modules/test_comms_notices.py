import uuid

from httpx import AsyncClient

from app.modules.comms.adapters import FAKE
from tests.attendance_helpers import att_school
from tests.comms_helpers import C, comms_on
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P


async def _parent(client: AsyncClient, owner, setup, kid):  # type: ignore[no-untyped-def]
    g = (
        await client.post(
            f"{P}/students/{kid['id']}/guardians",
            headers=owner,
            json={
                "relation": "father",
                "guardian": {"first_name": "Raj", "last_name": "Verma", "phones": [random_phone()]},
            },
        )
    ).json()["items"][0]
    inv = await client.post(f"{P}/guardians/{g['id']}/invite", headers=owner)
    return bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))


async def test_notice_reaches_a_section_and_tracks_reading(client: AsyncClient) -> None:
    FAKE.sent.clear()
    setup, owner, _, secs, sec, kids, th = await att_school(client, pupils=2)
    await comms_on(client, owner, setup)
    p0 = await _parent(client, owner, setup, kids[0])
    p1 = await _parent(client, owner, setup, kids[1])
    await client.put(
        "/api/v1/me/push-devices",
        headers=p0,
        json={"platform": "android", "token": "fcm-token-abcdefghij"},
    )
    other = secs["Class 7 A"]["id"]
    nope = await client.post(
        f"{C}/notices",
        headers=th,
        json={
            "school_id": str(setup.jaipur),
            "title": {"en": "Trip"},
            "body": {"en": "x"},
            "audience": "sections",
            "section_ids": [other],
        },
    )
    assert nope.status_code == 404
    whole = await client.post(
        f"{C}/notices",
        headers=th,
        json={
            "school_id": str(setup.jaipur),
            "title": {"en": "Trip"},
            "body": {"en": "x"},
            "audience": "school",
        },
    )
    assert whole.status_code == 404
    n = await client.post(
        f"{C}/notices",
        headers=th,
        json={
            "school_id": str(setup.jaipur),
            "title": {"en": "Picnic on Friday", "hi": "शुक्रवार को पिकनिक"},
            "body": {"en": "Bring lunch and a water bottle."},
            "audience": "sections",
            "section_ids": [sec],
            "needs_ack": True,
        },
    )
    assert n.status_code == 201, n.text
    pub = await client.post(f"{C}/notices/{n.json()['id']}/publish", headers=th)
    assert pub.json()["reached"] == 2
    again = await client.post(f"{C}/notices/{n.json()['id']}/publish", headers=th)
    assert again.json()["error"]["code"] == "comms.notice_published"
    assert [s["channel"] for s in FAKE.sent] == ["push"]  # only the parent with the app
    assert FAKE.sent[0]["to"] == "fcm-token-abcdefghij"
    mine = (await client.get("/api/v1/me/notices", headers=p0)).json()
    assert (mine["unread"], mine["items"][0]["title"]["hi"]) == (1, "शुक्रवार को पिकनिक")
    await client.post(f"/api/v1/me/notices/{n.json()['id']}/read", headers=p0)
    await client.post(f"/api/v1/me/notices/{n.json()['id']}/acknowledge", headers=p1)
    rec = (await client.get(f"{C}/notices/{n.json()['id']}/receipts", headers=th)).json()
    assert (rec["reached"], rec["read"], rec["acknowledged"]) == (2, 2, 1)
    stranger = await client.post(f"/api/v1/me/notices/{uuid.uuid4()}/read", headers=p0)
    assert stranger.status_code == 404
