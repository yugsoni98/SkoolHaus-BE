"""Odd input is refused with a 4xx, never a server error (found by the SkoolHaus QA suite's
contract run, API-CON-01)."""

from httpx import AsyncClient

from app.core.http.text_guard import body_has_null
from tests.access_helpers import make_org_setup, switch_on
from tests.identity_helpers import bearer, token_for
from tests.people_helpers import school_year

API = "/api/v1"


def test_only_a_real_null_character_counts() -> None:
    assert body_has_null(b'{"name": "a\\u0000b"}')
    assert body_has_null(b'{"a\\u0000": 1}')
    assert body_has_null(b'[{"x": ["\\u0000"]}]')
    # An escaped backslash followed by the letters u0000 is ordinary text.
    assert not body_has_null(b'{"name": "a\\\\u0000b"}')
    assert not body_has_null(b'{"name": "plain"}')
    assert not body_has_null(b"not json \\u0000")


async def test_a_null_character_in_text_is_refused(client: AsyncClient) -> None:
    setup = await make_org_setup()
    await switch_on(setup.org_id, setup.jaipur, "timetable", "fees")
    h = bearer(await token_for(setup.org_id, setup.owner_id), setup.jaipur)
    school = str(setup.jaipur)
    for method, path, body in (
        ("POST", "/timetable/rooms", {"school_id": school, "code": "R1", "name": "Lab\u0000"}),
        ("POST", "/access/roles", {"name": {"en": "Clerk\u0000"}}),
        ("POST", "/academic/houses", {"school_id": school, "name": {"en\u0000": "Red"}}),
        (
            "PUT",
            "/fees/gateway-account",
            {
                "school_id": school,
                "provider": "razorpay",
                "key_id": "k\u0000",
                "key_secret": "s",
                "webhook_secret": "w",
            },
        ),
    ):
        r = await client.request(method, API + path, headers=h, json=body)
        assert r.status_code == 422, (path, r.status_code, r.text)
        assert r.json()["error"]["code"] == "request.invalid"
    r = await client.get(
        f"{API}/academic/years", headers=h, params={"school_id": school, "x": "a\x00"}
    )
    assert r.status_code == 422, r.text
    # The same text without it is saved.
    r = await client.post(
        f"{API}/timetable/rooms", headers=h, json={"school_id": school, "code": "R1", "name": "Lab"}
    )
    assert r.status_code == 201, r.text


async def test_a_class_name_cant_be_cleared(client: AsyncClient) -> None:
    _setup, owner, year, _secs = await school_year(client)
    tree = (
        await client.get(f"{API}/academic/structure", headers=owner, params={"year_id": year["id"]})
    ).json()
    cls = tree["classes"][0]
    r = await client.patch(
        f"{API}/academic/classes/{cls['id']}", headers=owner, json={"name": None}
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "request.field_required"
    # The class keeps its name, so a section can still be added to it.
    r = await client.post(
        f"{API}/academic/sections", headers=owner, json={"class_id": cls["id"], "name": "Z"}
    )
    assert r.status_code == 201, r.text


async def test_message_log_and_usage_refuse_bad_values(client: AsyncClient) -> None:
    setup = await make_org_setup()
    await switch_on(setup.org_id, setup.jaipur, "comms")
    h = bearer(await token_for(setup.org_id, setup.owner_id), setup.jaipur)
    school = str(setup.jaipur)
    for params in ({"limit": -5}, {"limit": 0}, {"limit": 10_000}, {"status": "x" * 50}):
        r = await client.get(
            f"{API}/comms/messages", headers=h, params={"school_id": school, **params}
        )
        assert r.status_code == 422, (params, r.text)
    for month in ("\U0007f98d", "2026-13", "2026-1", "soon"):
        r = await client.get(
            f"{API}/comms/usage", headers=h, params={"school_id": school, "month": month}
        )
        assert r.status_code == 422, (month, r.text)
    r = await client.get(
        f"{API}/comms/usage", headers=h, params={"school_id": school, "month": "2026-08"}
    )
    assert r.status_code == 200, r.text


async def test_one_phone_registers_for_notifications_in_two_trusts(client: AsyncClient) -> None:
    first = await make_org_setup()
    second = await make_org_setup()
    body = {"platform": "android", "token": "fcm-token-shared-phone-1"}
    for setup in (first, second, first):
        h = bearer(await token_for(setup.org_id, setup.owner_id))
        r = await client.put(f"{API}/me/push-devices", headers=h, json=body)
        assert r.status_code == 200, r.text
