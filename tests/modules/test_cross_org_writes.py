"""A school id from another organisation is never taken as one of the organisation's own.

An organisation-wide role used to cover any school id at all, so the owner of one trust
could write fee heads, concessions, houses, rooms, punch machines and the SMS account into
another trust's school by naming its id, and that school was then blocked from doing the
same for itself (found by the SkoolHaus QA suite, ISO-ORG-03).
"""

import uuid

from httpx import AsyncClient

from tests.access_helpers import make_org_setup, switch_on
from tests.identity_helpers import bearer, token_for

API = "/api/v1"
MODULES = ("fees", "timetable", "attendance", "comms")


def _writes(school: str) -> list[tuple[str, str, dict[str, object]]]:
    return [
        (
            "POST",
            "/fees/heads",
            {"school_id": school, "code": "ISO1", "name": {"en": "Iso"}, "kind": "tuition"},
        ),
        (
            "POST",
            "/fees/concessions",
            {
                "school_id": school,
                "code": "ISO1",
                "name": "Iso",
                "kind": "percent",
                "value": 10,
                "head_kinds": ["tuition"],
                "needs_approval": True,
            },
        ),
        (
            "POST",
            "/academic/years",
            {
                "school_id": school,
                "name": "2031-32",
                "start_date": "2031-04-01",
                "end_date": "2032-03-31",
                "board": "cbse",
            },
        ),
        ("POST", "/academic/houses", {"school_id": school, "name": {"en": "Iso"}}),
        ("POST", "/timetable/rooms", {"school_id": school, "code": "ISO1", "name": "Iso"}),
        ("POST", "/attendance/devices", {"school_id": school, "serial": "ISO1", "name": "Gate"}),
        (
            "PUT",
            "/comms/providers",
            {
                "school_id": school,
                "channel": "sms",
                "provider": "fake",
                "config": {},
                "active": True,
            },
        ),
        (
            "POST",
            "/people/students",
            {
                "school_id": school,
                "first_name": "Iso",
                "last_name": "Check",
                "birth_date": "2019-06-01",
                "gender": "female",
            },
        ),
    ]


async def test_another_organisations_school_is_refused_and_stays_free(client: AsyncClient) -> None:
    ours = await make_org_setup()
    theirs = await make_org_setup()
    for s in (ours.jaipur, theirs.jaipur):
        org = ours.org_id if s == ours.jaipur else theirs.org_id
        await switch_on(org, s, *MODULES)
    me = bearer(await token_for(ours.org_id, ours.owner_id), ours.jaipur)
    them = bearer(await token_for(theirs.org_id, theirs.owner_id), theirs.jaipur)

    for method, path, body in _writes(str(theirs.jaipur)):
        r = await client.request(method, API + path, headers=me, json=body)
        assert r.status_code in (403, 404), (path, r.status_code, r.text)

    # Nothing was left behind in their school: they can still do each for themselves.
    r = await client.post(
        f"{API}/fees/heads",
        headers=them,
        json={
            "school_id": str(theirs.jaipur),
            "code": "ISO1",
            "name": {"en": "Own"},
            "kind": "tuition",
        },
    )
    assert r.status_code == 201, r.text
    r = await client.put(
        f"{API}/comms/providers",
        headers=them,
        json={
            "school_id": str(theirs.jaipur),
            "channel": "sms",
            "provider": "fake",
            "config": {},
            "active": True,
        },
    )
    assert r.status_code == 200, r.text


async def test_another_organisations_school_in_the_header_is_refused(client: AsyncClient) -> None:
    ours = await make_org_setup()
    theirs = await make_org_setup()
    me = bearer(await token_for(ours.org_id, ours.owner_id), theirs.jaipur)
    r = await client.get(
        f"{API}/academic/years", headers=me, params={"school_id": str(theirs.jaipur)}
    )
    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "access.school_denied"


async def test_an_unknown_school_id_is_not_found(client: AsyncClient) -> None:
    ours = await make_org_setup()
    me = bearer(await token_for(ours.org_id, ours.owner_id), ours.jaipur)
    r = await client.post(
        f"{API}/academic/years",
        headers=me,
        json={
            "school_id": str(uuid.uuid4()),
            "name": "2031-32",
            "start_date": "2031-04-01",
            "end_date": "2032-03-31",
        },
    )
    assert r.status_code == 404, r.text


async def test_the_owner_still_reaches_every_school_of_their_own(client: AsyncClient) -> None:
    ours = await make_org_setup()
    me = bearer(await token_for(ours.org_id, ours.owner_id))
    for school in (ours.jaipur, ours.ajmer):
        r = await client.post(
            f"{API}/academic/houses",
            headers={**me, "X-School-Id": str(school)},
            json={"school_id": str(school), "name": {"en": "Red"}},
        )
        assert r.status_code == 201, r.text
