"""What the Settings screen reads and saves: the form schema, saving a module's settings
together, errors by field, and the audit entries."""

from httpx import AsyncClient

from tests.access_helpers import make_member, make_org_setup
from tests.identity_helpers import bearer, token_for

URL = "/api/v1/platform/settings"


async def test_schema_describes_every_module_field(client: AsyncClient) -> None:
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    r = await client.get(f"{URL}/schema", headers=owner)
    assert r.status_code == 200, r.text
    mods = {m["key"]: m for m in r.json()["modules"]}
    assert {"academic", "attendance", "fees", "comms", "people", "admissions"} <= set(mods)
    assert mods["academic"]["name"]["en"]
    fields = {f["key"]: f for m in mods.values() for f in m["fields"] if m["key"] == "academic"}
    normal = fields["section_normal_limit"]
    assert normal["type"] == "integer"
    assert (normal["default"], normal["minimum"], normal["maximum"]) == (40, 1, 80)
    assert normal["label"] == "Normal section size"
    assert normal["help"]
    assert fields["class_naming"]["type"] == "choice"
    assert fields["class_naming"]["choices"] == ["digits", "roman"]
    assert fields["class_naming"]["choice_labels"]["roman"] == "I, II, III"
    assert fields["use_pre_primary"]["type"] == "boolean"
    assert fields["disabled_board_rules"]["type"] == "list"

    att = {f["key"]: f for f in mods["attendance"]["fields"]}
    # A pattern like ^(daily|period)$ is a choice; HH:MM is a time
    assert att["mode"]["type"] == "choice"
    assert att["mode"]["choices"] == ["daily", "period"]
    assert att["staff_day_starts"]["type"] == "time"
    assert att["staff_half_day_hours"]["type"] == "number"
    comms = {f["key"]: f for f in mods["comms"]["fields"]}
    assert comms["monthly_cap"]["type"] == "integer"
    assert comms["monthly_cap"]["nullable"]
    assert comms["prices"]["type"] == "map"
    assert comms["prices"]["value_type"] == "integer"
    assert comms["monthly_cap"]["unit"] == "paise"
    people = {f["key"]: f for f in mods["people"]["fields"]}
    assert people["last_class"]["type"] == "text"
    assert people["last_class"]["max_length"] == 8

    # Every field of every model is described, so new ones appear on the screen
    from app.core.modules.registry import ModuleRegistry  # noqa: F401
    from app.main import app

    for m in app.state.registry.manifests:
        if m.settings_schema is not None:
            assert [f["key"] for f in mods[m.key]["fields"]] == list(m.settings_schema.model_fields)


async def test_schema_uses_a_fields_own_title_and_description() -> None:
    from pydantic import BaseModel, Field

    from app.modules.platform.settings_schema import describe

    class Sample(BaseModel):
        late_fee: int = Field(0, ge=0, title="Late fee", description="Added after the due date")
        strange_one: dict[str, list[int]] = {}

    late, odd = describe("sample", Sample)
    assert (late["label"], late["help"], late["type"]) == (
        "Late fee",
        "Added after the due date",
        "integer",
    )
    assert (odd["label"], odd["type"]) == ("Strange one", "json")


async def test_save_a_module_together_and_errors_by_field(client: AsyncClient) -> None:
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    school = str(setup.jaipur)

    # Raising the normal limit above the old hard limit only works with both together
    one = await client.put(
        URL,
        headers=owner,
        json={"module": "academic", "key": "section_normal_limit", "value": 50},
    )
    assert one.status_code == 422
    err = one.json()["error"]
    assert err["details"]["key"] == "section_normal_limit"
    assert err["details"]["errors"] == ["the hard limit can't be below the normal limit"]
    both = await client.put(
        f"{URL}/academic",
        headers=owner,
        json={"values": {"section_normal_limit": 50, "section_hard_limit": 55}},
    )
    assert both.status_code == 200, both.text
    assert both.json()["values"] == {"section_normal_limit": 50, "section_hard_limit": 55}

    # Several bad values: each error sits under its own field, and nothing is saved
    bad = await client.put(
        f"{URL}/academic",
        headers=owner,
        json={
            "school_id": school,
            "values": {"class_naming": "letters", "section_normal_limit": 0},
        },
    )
    assert bad.status_code == 422
    fields = bad.json()["error"]["details"]["fields"]
    assert set(fields) == {"class_naming", "section_normal_limit"}
    got = (await client.get(URL, headers=owner, params={"school_id": school})).json()
    assert got["modules"]["academic"]["class_naming"]["source"] == "default"
    unknown = await client.put(f"{URL}/academic", headers=owner, json={"values": {"nope": 1}})
    assert unknown.status_code == 422
    assert unknown.json()["error"]["details"]["fields"] == {"nope": ["Unknown setting"]}
    assert (
        await client.put(f"{URL}/nope", headers=owner, json={"values": {"x": 1}})
    ).status_code == 404

    # School values; clearing one falls back to the organisation's
    r = await client.put(
        f"{URL}/attendance",
        headers=owner,
        json={"school_id": school, "values": {"mode": "period", "minimum_percent": 80}},
    )
    assert r.status_code == 200, r.text
    r = await client.put(
        f"{URL}/attendance",
        headers=owner,
        json={"school_id": school, "values": {"mode": None}},
    )
    assert r.status_code == 200
    att = (await client.get(URL, headers=owner, params={"school_id": school})).json()["modules"][
        "attendance"
    ]
    assert att["mode"] == {"value": "daily", "source": "default"}
    assert att["minimum_percent"] == {"value": 80, "source": "school"}

    # Each change is in the audit log with its value before and after
    log = await client.get(
        "/api/v1/audit/events",
        headers=owner,
        params={"action": "platform.setting.changed", "limit": 50},
    )
    changes = [
        (i["changes"]["key"], i["changes"]["before"], i["changes"]["after"])
        for i in log.json()["items"]
    ]
    assert ("section_normal_limit", None, 50) in changes
    assert ("section_hard_limit", None, 55) in changes
    assert ("mode", "period", None) in changes
    assert not any(k == "class_naming" for k, _, _ in changes)


async def test_clearing_a_school_value_is_checked_with_the_fallback(client: AsyncClient) -> None:
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    school = str(setup.ajmer)
    r = await client.put(
        f"{URL}/academic",
        headers=owner,
        json={
            "school_id": school,
            "values": {"section_normal_limit": 30, "section_hard_limit": 35},
        },
    )
    assert r.status_code == 200
    # Clearing Ajmer's normal limit would bring back the organisation's 40, above its own 35
    r = await client.put(
        f"{URL}/academic",
        headers=owner,
        json={"school_id": school, "values": {"section_normal_limit": None}},
    )
    assert r.status_code == 422
    # Organisation changes that still fit Ajmer's own 30 and 35 are fine
    r = await client.put(
        f"{URL}/academic",
        headers=owner,
        json={"values": {"section_normal_limit": 38, "section_hard_limit": 45}},
    )
    assert r.status_code == 200, r.text
    got = await client.get(URL, headers=owner, params={"school_id": school})
    assert got.status_code == 200
    assert got.json()["modules"]["academic"]["section_hard_limit"]["value"] == 35


async def test_organisation_change_that_breaks_a_school_is_refused(client: AsyncClient) -> None:
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    school = str(setup.ajmer)
    # Ajmer keeps only its own hard limit, 42 (the organisation's normal limit is 40)
    r = await client.put(
        f"{URL}/academic",
        headers=owner,
        json={"school_id": school, "values": {"section_hard_limit": 42}},
    )
    assert r.status_code == 200
    r = await client.put(
        f"{URL}/academic", headers=owner, json={"values": {"section_normal_limit": 44}}
    )
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "settings.clashes_with_school"
    assert err["details"]["school_id"] == school
    assert "Ajmer" in err["message"]
    got = await client.get(URL, headers=owner, params={"school_id": school})
    assert got.status_code == 200
    assert got.json()["modules"]["academic"]["section_normal_limit"]["value"] == 40


async def test_who_may_see_and_change_settings(client: AsyncClient) -> None:
    setup = await make_org_setup()
    principal = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "principal", "schools", [setup.jaipur])
        )
    )
    school = str(setup.jaipur)
    assert (await client.get(f"{URL}/schema", headers=principal)).status_code == 200
    got = await client.get(URL, headers=principal, params={"school_id": school})
    assert got.status_code == 200
    r = await client.put(
        f"{URL}/timetable",
        headers=principal,
        json={"school_id": school, "values": {"tries": 8}},
    )
    assert r.status_code == 403  # a principal can read settings but not change them

    jadmin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.jaipur])
        )
    )
    r = await client.put(
        f"{URL}/timetable", headers=jadmin, json={"school_id": school, "values": {"tries": 8}}
    )
    assert r.status_code == 200, r.text
    r = await client.put(f"{URL}/timetable", headers=jadmin, json={"values": {"tries": 8}})
    assert r.status_code == 403  # the organisation level needs organisation-wide access
    r = await client.put(
        f"{URL}/timetable",
        headers=jadmin,
        json={"school_id": str(setup.ajmer), "values": {"tries": 8}},
    )
    assert r.status_code == 404
    teacher = bearer(await token_for(setup.org_id, await make_member(setup, "subject_teacher")))
    assert (await client.get(f"{URL}/schema", headers=teacher)).status_code == 403
