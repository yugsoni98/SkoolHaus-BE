import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.modules.access.models import Role, RolePermission
from app.modules.access.service import upgrade_templates
from app.modules.access.templates import CURRENT_VERSION
from app.modules.platform.profile import contrast, text_colour_for
from tests.access_helpers import make_member, make_org_setup
from tests.identity_helpers import bearer, token_for


def test_contrast_matches_known_values() -> None:
    assert round(contrast("#FFFFFF", "#000000"), 1) == 21.0
    assert text_colour_for("#1A73E8") == "#FFFFFF"
    assert text_colour_for("#FFE082") == "#1F2937"
    assert text_colour_for("#8A8A8A") is None  # mid grey reads badly with both


async def test_school_profile_branding_and_week(client: AsyncClient) -> None:
    setup = await make_org_setup()
    admin = bearer(await token_for(setup.org_id, await make_member(setup, "school_admin")))
    url = f"/api/v1/platform/schools/{setup.jaipur}"
    r = await client.patch(
        url,
        headers=admin,
        json={
            "name": {"en": "Saraswati Vidya Mandir, Jaipur", "hi": "सरस्वती विद्या मंदिर, जयपुर"},
            "udise_code": "08120100101",
            "board_affiliations": [
                {"board": "cbse", "affiliation_number": "1730001", "grades": ["1", "12"]}
            ],
            "address": {
                "lines": ["Malviya Nagar"],
                "city": "Jaipur",
                "state": "Rajasthan",
                "pin": "302017",
            },
            "medium": ["en", "hi"],
            "saturdays_off": [2, 4],
            "branding": {"primary": "#1a73e8", "accent": "#FFE082"},
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["branding"]["primary"] == "#1A73E8"
    assert body["branding"]["on_primary"] == "#FFFFFF"
    assert body["branding"]["on_accent"] == "#1F2937"
    assert body["saturdays_off"] == [2, 4]
    assert (await client.get(url, headers=admin)).json()["udise_code"] == "08120100101"
    for bad in (
        {"udise_code": "1234"},
        {"branding": {"primary": "#8A8A8A"}},
        {"address": {"pin": "02017"}},
        {"address": {"state": "Atlantis"}},
        {"medium": ["xx"]},
        {"working_days": [7]},
        {"name": {"hi": "केवल"}},
        {"board_affiliations": [{"board": "unknown"}]},
        {"timezone": "Mars/Base"},
    ):
        assert (await client.patch(url, headers=admin, json=bad)).status_code == 422, bad

    events = await client.get(
        "/api/v1/audit/events", headers=admin, params={"action": "platform.school.changed"}
    )
    assert events.json()["items"][0]["changes"]["udise_code"]["after"] == "08120100101"

    teacher = bearer(await token_for(setup.org_id, await make_member(setup, "class_teacher")))
    assert (await client.patch(url, headers=teacher, json={"medium": ["en"]})).status_code == 403
    ajmer_admin = bearer(
        await token_for(
            setup.org_id, await make_member(setup, "school_admin", "schools", [setup.ajmer])
        )
    )
    assert (await client.get(url, headers=ajmer_admin)).status_code == 404


async def test_no_school_role_adds_schools_or_switches_modules(client: AsyncClient) -> None:
    """Onboarding, new schools and modules are the SkoolHaus team's work, not a school's."""
    setup = await make_org_setup()
    owner = bearer(await token_for(setup.org_id, setup.owner_id))
    body = {"name": {"en": "Saraswati Vidya Mandir, Udaipur"}, "code": "U1"}
    r = await client.post("/api/v1/platform/schools", headers=owner, json=body)
    assert r.status_code == 405, r.text
    r = await client.put(
        f"/api/v1/platform/schools/{setup.jaipur}/modules/fees",
        headers=owner,
        json={"enabled": True},
    )
    assert r.status_code in (404, 405), r.text
    codes = (await client.get("/api/v1/me/permissions", headers=owner)).json()["codes"]
    assert "platform.module.manage" not in codes


async def test_language_list_marks_indian_languages(client: AsyncClient) -> None:
    setup = await make_org_setup()
    h = bearer(await token_for(setup.org_id, await make_member(setup, "front_desk")))
    langs = {
        x["code"]: x for x in (await client.get("/api/v1/platform/languages", headers=h)).json()
    }
    assert langs["hi"]["native_name"] == "हिन्दी"
    assert langs["hi"]["indian"] is True
    assert langs["en"]["indian"] is False
    assert len([x for x in langs.values() if x["indian"]]) == 22
    assert "Rajasthan" in (await client.get("/api/v1/platform/states", headers=h)).json()["items"]


@pytest.mark.usefixtures("app")
async def test_old_template_roles_get_new_codes_once() -> None:
    setup = await make_org_setup()
    role_id = setup.roles["principal"]
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        await db.execute(
            text("DELETE FROM role_permission WHERE role_id = :r AND code = 'academic.year.read'"),
            {"r": role_id},
        )
        await db.execute(text("UPDATE role SET template_version = 1 WHERE id = :r"), {"r": role_id})
        # The school removed a B1 code from its copy; that choice must survive the upgrade.
        await db.execute(
            text("DELETE FROM role_permission WHERE role_id = :r AND code = 'audit.event.read'"),
            {"r": role_id},
        )
    async with unit_of_work() as db:
        assert await upgrade_templates(db) >= 1
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        codes = set(
            (
                await db.execute(
                    select(RolePermission.code).where(RolePermission.role_id == role_id)
                )
            ).scalars()
        )
        role = await db.get(Role, role_id)
        assert role is not None
    assert "audit.event.read" not in codes
    assert role.template_version == CURRENT_VERSION
    assert "academic.year.read" in codes  # the B2 code came back
    assert "academic.assignment.manage" in codes
    async with unit_of_work() as db:
        assert await upgrade_templates(db) == 0  # a second run changes nothing
