from httpx import AsyncClient

from tests.access_helpers import make_member, make_org_setup
from tests.identity_helpers import bearer, token_for


async def test_settings_layer_school_over_organisation_over_default(client: AsyncClient) -> None:
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    url = "/api/v1/platform/settings"
    base = (await client.get(url, headers=owner)).json()["modules"]["academic"]
    assert base["section_normal_limit"] == {"value": 40, "source": "default"}

    r = await client.put(
        url, headers=owner, json={"module": "academic", "key": "section_normal_limit", "value": 35}
    )
    assert r.status_code == 200, r.text
    r = await client.put(
        url,
        headers=owner,
        json={
            "module": "academic",
            "key": "section_normal_limit",
            "value": 30,
            "school_id": str(setup.ajmer),
        },
    )
    assert r.status_code == 200
    jaipur = (await client.get(url, headers=owner, params={"school_id": str(setup.jaipur)})).json()[
        "modules"
    ]["academic"]["section_normal_limit"]
    ajmer = (await client.get(url, headers=owner, params={"school_id": str(setup.ajmer)})).json()[
        "modules"
    ]["academic"]["section_normal_limit"]
    assert jaipur == {"value": 35, "source": "organisation"}
    assert ajmer == {"value": 30, "source": "school"}

    # Clearing the school value falls back to the organisation's.
    await client.put(
        url,
        headers=owner,
        json={
            "module": "academic",
            "key": "section_normal_limit",
            "value": None,
            "school_id": str(setup.ajmer),
        },
    )
    ajmer = (await client.get(url, headers=owner, params={"school_id": str(setup.ajmer)})).json()[
        "modules"
    ]["academic"]["section_normal_limit"]
    assert ajmer["source"] == "organisation"

    for bad in (
        {"module": "academic", "key": "section_hard_limit", "value": 20},  # below 35
        {"module": "academic", "key": "nope", "value": 1},
        {"module": "academic", "key": "pre_primary_names", "value": "kg"},
    ):
        assert (await client.put(url, headers=owner, json=bad)).status_code == 422, bad
    assert (
        await client.put(url, headers=owner, json={"module": "nope", "key": "x", "value": 1})
    ).status_code == 404

    jadmin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.jaipur])
        )
    )
    r = await client.put(
        url, headers=jadmin, json={"module": "academic", "key": "use_pre_primary", "value": False}
    )
    assert r.status_code == 403  # organisation level needs organisation-wide access
    r = await client.put(
        url,
        headers=jadmin,
        json={
            "module": "academic",
            "key": "use_pre_primary",
            "value": False,
            "school_id": str(setup.ajmer),
        },
    )
    assert r.status_code == 404


async def test_custom_fields_validate_and_hide(client: AsyncClient) -> None:
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    url = "/api/v1/platform/custom-fields"
    r = await client.post(
        url,
        headers=owner,
        json={
            "entity": "school",
            "key": "trust_reg_no",
            "label": {"en": "Trust registration"},
            "field_type": "text",
            "required": True,
            "rules": {"pattern": "upper_alphanumeric", "max_length": 20},
        },
    )
    assert r.status_code == 201, r.text
    await client.post(
        url,
        headers=owner,
        json={
            "entity": "school",
            "key": "campus",
            "label": {"en": "Campus type"},
            "field_type": "single_choice",
            "rules": {
                "choices": [
                    {"value": "urban", "label": {"en": "Urban"}},
                    {"value": "rural", "label": {"en": "Rural"}},
                ]
            },
        },
    )
    secret = await client.post(
        url,
        headers=owner,
        json={
            "entity": "school",
            "key": "bank_note",
            "label": {"en": "Bank note"},
            "field_type": "text",
            "read_permission": "platform.setting.manage",
        },
    )
    assert secret.status_code == 201
    assert (
        await client.post(
            url,
            headers=owner,
            json={
                "entity": "school",
                "key": "x1",
                "label": {"en": "X"},
                "field_type": "single_choice",
            },
        )
    ).status_code == 422  # a choice field needs choices

    school = f"/api/v1/platform/schools/{setup.jaipur}"
    bad = await client.patch(
        school,
        headers=owner,
        json={"custom": {"trust_reg_no": "abc-1", "campus": "space", "unknown": 1}},
    )
    assert bad.status_code == 422
    assert set(bad.json()["error"]["details"]["fields"]) == {"trust_reg_no", "campus", "unknown"}
    ok = await client.patch(
        school,
        headers=owner,
        json={"custom": {"trust_reg_no": "RJ2019T44", "campus": "urban", "bank_note": "private"}},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["custom"]["bank_note"] == "private"

    teacher = bearer(await token_for(setup.org_id, await make_member(setup, "class_teacher")))
    seen = (await client.get(school, headers=teacher)).json()["custom"]
    assert seen == {"trust_reg_no": "RJ2019T44", "campus": "urban"}

    # Retiring hides the field and its value but keeps the value stored.
    await client.delete(f"{url}/{secret.json()['id']}", headers=owner)
    assert "bank_note" not in (await client.get(school, headers=owner)).json()["custom"]
    listed = (await client.get(url, headers=owner, params={"include_retired": True})).json()
    assert {d["key"] for d in listed["items"]} >= {"bank_note"}
    # Required still holds on later saves.
    r = await client.patch(school, headers=owner, json={"custom": {"trust_reg_no": None}})
    assert r.json()["error"]["details"]["fields"]["trust_reg_no"] == "is required"
