"""Grant rules across schools: shared roles, per-code scope, sections and children scope."""

import uuid

import pytest
from httpx import AsyncClient

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.errors import Forbidden, ValidationFailed
from app.modules.access import permissions, service
from app.modules.access.models import Role
from app.modules.access.permissions import Scope
from tests.access_helpers import get_account, grantor_for, make_member, make_org_setup
from tests.identity_helpers import bearer, token_for


async def _run(setup, fn):  # type: ignore[no-untyped-def]
    async with unit_of_work() as s:
        await apply_tenant(s, setup.org_id)
        with tenant_scope(TenantContext(org_id=setup.org_id)):
            return await fn(s)


async def test_school_admin_cannot_create_or_edit_shared_roles() -> None:
    setup = await make_org_setup()
    admin = await make_member(setup, "school_admin", "schools", [setup.jaipur])
    g = await grantor_for(setup, admin)
    with pytest.raises(Forbidden) as e:
        await _run(
            setup, lambda s: service.create_role(s, g, {"en": "X"}, {"identity.account.read"})
        )
    assert e.value.code == "access.role_org_only"
    with pytest.raises(Forbidden) as e:
        await _run(
            setup,
            lambda s: service.update_role(
                s, g, setup.roles["principal"], None, {"fees.payment.refund"}
            ),
        )
    assert e.value.code == "access.role_org_only"
    go = await grantor_for(setup, setup.owner_id)
    role = await _run(setup, lambda s: service.create_role(s, go, {"en": "Y"}, set()))
    with pytest.raises(Forbidden) as e:
        await _run(setup, lambda s: service.delete_role(s, g, role.id))
    assert e.value.code == "access.role_org_only"


async def test_sensitive_code_forces_mfa_on_the_role_and_its_holders() -> None:
    setup = await make_org_setup()
    go = await grantor_for(setup, setup.owner_id)
    refunder = await _run(
        setup,
        lambda s: service.create_role(
            s, go, {"en": "Refunds"}, {"fees.payment.refund"}, mfa_required=False
        ),
    )
    assert refunder.mfa_required is True
    plain = await _run(setup, lambda s: service.create_role(s, go, {"en": "Plain"}, set()))
    assert plain.mfa_required is False
    member = await make_member(setup, "front_desk")
    await _run(setup, lambda s: service.assign(s, go, member, plain.id, "organisation"))
    assert (await get_account(setup, member)).mfa_required is False
    await _run(
        setup,
        lambda s: service.update_role(s, go, plain.id, None, {"people.student.read_identity"}),
    )
    async with unit_of_work() as s:
        await apply_tenant(s, setup.org_id)
        row = await s.get(Role, plain.id)
        assert row is not None
        assert row.mfa_required is True
    assert (await get_account(setup, member)).mfa_required is True


async def test_grant_is_bounded_by_the_grantors_own_scope_for_each_code() -> None:
    setup = await make_org_setup()
    go = await grantor_for(setup, setup.owner_id)
    # Manages assignments organisation-wide, but holds the accountant's codes for Jaipur only.
    assigner = await _run(
        setup,
        lambda s: service.create_role(
            s, go, {"en": "Assigner"}, {"access.assignment.manage", "platform.school.read"}
        ),
    )
    person = await make_member(setup, "front_desk", "schools", [setup.jaipur])
    await _run(setup, lambda s: service.assign(s, go, person, assigner.id, "organisation"))
    await _run(
        setup,
        lambda s: service.assign(
            s, go, person, setup.roles["accountant"], "schools", [setup.jaipur]
        ),
    )
    g = await grantor_for(setup, person)
    target = await make_member(setup, "front_desk", "schools", [setup.jaipur])
    acct_role = setup.roles["accountant"]
    for scope_type, schools in (("organisation", None), ("schools", [setup.ajmer])):
        with pytest.raises(Forbidden) as e:
            await _run(
                setup,
                lambda s, t=scope_type, sc=schools: service.assign(s, g, target, acct_role, t, sc),
            )
        assert e.value.code == "access.scope_too_wide"
        assert "platform.school.read" not in e.value.details["codes"]
    ok = await _run(
        setup, lambda s: service.assign(s, g, target, acct_role, "schools", [setup.jaipur])
    )
    assert ok.school_ids == [str(setup.jaipur)]


async def test_sections_assignment_stays_in_the_grantors_schools() -> None:
    setup = await make_org_setup()
    admin = await make_member(setup, "school_admin", "schools", [setup.jaipur])
    g = await grantor_for(setup, admin)
    teacher = await make_member(setup, "front_desk", "schools", [setup.jaipur])
    ct = setup.roles["class_teacher"]
    for schools in ([], [setup.ajmer]):
        with pytest.raises(Forbidden) as e:
            await _run(
                setup, lambda s, sc=schools: service.assign(s, g, teacher, ct, "sections", sc)
            )
        assert e.value.code == "access.scope_too_wide"
    await _run(setup, lambda s: service.assign(s, g, teacher, ct, "sections", [setup.jaipur]))
    # The teacher teaches in both schools; the assignment reaches only Jaipur's sections.
    sec_j, sec_a = uuid.uuid4(), uuid.uuid4()

    async def taught(_db, _acct):  # type: ignore[no-untyped-def]
        return [(sec_j, setup.jaipur), (sec_a, setup.ajmer)]

    original = permissions._section_resolver
    permissions.set_section_resolver(taught)
    try:
        async with unit_of_work() as s:
            await apply_tenant(s, setup.org_id)
            eff = await permissions.compute(s, teacher)
    finally:
        permissions._section_resolver = original
    reached = eff.scope("platform.school.read")
    assert sec_j in reached.sections
    assert sec_a not in reached.sections
    assert setup.ajmer not in reached.section_schools


async def test_children_scope_is_refused_until_built() -> None:
    setup = await make_org_setup()
    go = await grantor_for(setup, setup.owner_id)
    target = await make_member(setup, "front_desk")
    with pytest.raises(ValidationFailed) as e:
        await _run(
            setup, lambda s: service.assign(s, go, target, setup.roles["guardian"], "children")
        )
    assert e.value.code == "access.scope_not_available"


def test_scope_contains_checks_sections() -> None:
    j, a, sec = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    school_j = Scope(schools=frozenset({j}))
    assert school_j.contains(Scope(sections=frozenset({sec}), section_schools=frozenset({j})))
    assert not school_j.contains(Scope(sections=frozenset({sec}), section_schools=frozenset({a})))
    teaches = Scope(sections=frozenset({sec}), section_schools=frozenset({a}))
    assert teaches.contains(Scope(sections=frozenset({sec}), section_schools=frozenset({a})))
    assert not Scope().contains(Scope(sections=frozenset({sec}), section_schools=frozenset({a})))


async def test_lower_roles_cannot_lock_out_higher_ones(client: AsyncClient) -> None:
    setup = await make_org_setup()
    u = "/api/v1/identity/accounts"
    jaipur_admin = await make_member(setup, "school_admin", "schools", [setup.jaipur])
    h = bearer(await token_for(setup.org_id, jaipur_admin))
    # A principal of both schools holds more than the Jaipur admin does.
    both = await make_member(setup, "principal", "schools", [setup.jaipur, setup.ajmer])
    r = await client.patch(f"{u}/{both}", headers=h, json={"action": "disable"})
    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "access.target_outranks"
    desk = await make_member(setup, "front_desk", "schools", [setup.jaipur])
    r = await client.patch(f"{u}/{desk}", headers=h, json={"action": "lock"})
    assert r.status_code == 200, r.text
    # Even an organisation-wide admin can't act on the owner.
    org_admin = await make_member(setup, "school_admin")
    ho = bearer(await token_for(setup.org_id, org_admin))
    r = await client.patch(f"{u}/{setup.owner_id}", headers=ho, json={"action": "disable"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "access.owner_only"
    assert (await get_account(setup, setup.owner_id)).status != "disabled"
    r = await client.patch(f"{u}/{both}", headers=ho, json={"action": "lock"})
    assert r.status_code == 200, r.text


async def test_only_an_owner_records_an_owners_leaving(client: AsyncClient) -> None:
    setup = await make_org_setup()
    owner_h = bearer(await token_for(setup.org_id, setup.owner_id))
    prof = await client.post(
        "/api/v1/people/staff",
        headers=owner_h,
        json={
            "account_id": str(setup.owner_id),
            "designation": "Director",
            "main_school_id": str(setup.jaipur),
            "joined_on": "2020-04-01",
        },
    )
    assert prof.status_code == 201, prof.text
    hr = bearer(await token_for(setup.org_id, await make_member(setup, "hr")))
    r = await client.post(
        f"/api/v1/people/staff/{prof.json()['id']}/leave",
        headers=hr,
        json={"on": "2026-12-31", "reason": "Resigned"},
    )
    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "access.owner_only"
