import pytest

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.errors import Conflict, Forbidden, ValidationFailed
from app.modules.access import permissions, service
from app.modules.access.models import RoleAssignment
from app.modules.access.templates import TEMPLATES
from tests.access_helpers import (
    get_account,
    grantor_for,
    make_member,
    make_org_setup,
)


async def _run(setup, fn):  # type: ignore[no-untyped-def]
    async with unit_of_work() as s:
        await apply_tenant(s, setup.org_id)
        with tenant_scope(TenantContext(org_id=setup.org_id)):
            return await fn(s)


async def test_bootstrap_owner_is_invited_requires_mfa_and_holds_admin_codes() -> None:
    setup = await make_org_setup()
    owner = await get_account(setup, setup.owner_id)
    assert owner.status == "invited"
    assert owner.mfa_required is True
    g = await grantor_for(setup, setup.owner_id)
    assert g.perms.scope("access.assignment.manage").org
    assert "org_owner" in g.perms.templates
    assert len(setup.roles) == len(TEMPLATES)


async def test_school_admin_cannot_reach_other_school() -> None:
    setup = await make_org_setup()
    admin = await make_member(setup, "school_admin", "schools", [setup.jaipur])
    teacher = await make_member(setup, "front_desk", "schools", [setup.jaipur])
    g = await grantor_for(setup, admin)
    ok = await _run(
        setup,
        lambda s: service.assign(
            s, g, teacher, setup.roles["class_teacher"], "schools", [setup.jaipur]
        ),
    )
    assert isinstance(ok, RoleAssignment)
    with pytest.raises(Forbidden) as e:
        await _run(
            setup,
            lambda s: service.assign(
                s, g, teacher, setup.roles["class_teacher"], "schools", [setup.ajmer]
            ),
        )
    assert e.value.code == "access.scope_too_wide"
    with pytest.raises(Forbidden):
        await _run(
            setup,
            lambda s: service.assign(s, g, teacher, setup.roles["class_teacher"], "organisation"),
        )


async def test_cannot_grant_permissions_you_lack() -> None:
    setup = await make_org_setup()
    principal = await make_member(setup, "principal")
    g = await grantor_for(setup, principal)
    with pytest.raises(Forbidden):  # principal has no access.role.manage at all
        await _run(setup, lambda s: service.create_role(s, g, {"en": "X"}, {"audit.event.read"}))
    admin = await make_member(setup, "school_admin")
    ga = await grantor_for(setup, admin)
    role = await _run(
        setup, lambda s: service.create_role(s, ga, {"en": "Helper"}, {"identity.account.read"})
    )
    assert role.system is False
    # A custom role holding only role-management can't add codes it doesn't hold.
    rm = await _run(
        setup, lambda s: service.create_role(s, ga, {"en": "Role editor"}, {"access.role.manage"})
    )
    editor = await make_member(setup, "front_desk")
    await _run(setup, lambda s: service.assign(s, ga, editor, rm.id, "organisation"))
    ge = await grantor_for(setup, editor)
    with pytest.raises(Forbidden) as e:
        await _run(
            setup,
            lambda s: service.create_role(s, ge, {"en": "Sneaky"}, {"identity.account.manage"}),
        )
    assert e.value.details["missing"] == ["identity.account.manage"]


async def test_platform_powers_cannot_be_put_in_a_school_role() -> None:
    setup = await make_org_setup()
    g = await grantor_for(setup, setup.owner_id)
    for code in ("platform_ops.impersonate", "superadmin", "platform_ops.operator.manage"):
        with pytest.raises(ValidationFailed):
            await _run(setup, lambda s, c=code: service.create_role(s, g, {"en": "X"}, {c}))


async def test_only_owner_makes_owners_and_last_owner_stays() -> None:
    setup = await make_org_setup()
    admin = await make_member(setup, "school_admin")
    target = await make_member(setup, "front_desk")
    ga = await grantor_for(setup, admin)
    with pytest.raises(Forbidden) as e:
        await _run(
            setup, lambda s: service.assign(s, ga, target, setup.roles["org_owner"], "organisation")
        )
    assert e.value.code == "access.owner_only"
    go = await grantor_for(setup, setup.owner_id)
    owner_row = await _run(setup, lambda s: _owner_assignment(s, setup.owner_id))
    with pytest.raises(Conflict) as c:
        await _run(setup, lambda s: service.unassign(s, go, owner_row))
    assert c.value.code == "access.last_owner"


async def _owner_assignment(s, account_id):  # type: ignore[no-untyped-def]
    from sqlalchemy import select

    return (
        await s.execute(select(RoleAssignment.id).where(RoleAssignment.account_id == account_id))
    ).scalar_one()


async def test_system_roles_cannot_be_changed_or_deleted() -> None:
    setup = await make_org_setup()
    g = await grantor_for(setup, setup.owner_id)
    with pytest.raises(Forbidden):
        await _run(
            setup, lambda s: service.update_role(s, g, setup.roles["org_owner"], None, set())
        )
    with pytest.raises(Forbidden):
        await _run(setup, lambda s: service.delete_role(s, g, setup.roles["org_owner"]))


async def test_role_change_applies_at_once() -> None:
    setup = await make_org_setup()
    admin = await make_member(setup, "school_admin")
    ga = await grantor_for(setup, admin)
    role = await _run(
        setup, lambda s: service.create_role(s, ga, {"en": "Reader"}, {"identity.account.read"})
    )
    member = await make_member(setup, "front_desk")
    await _run(setup, lambda s: service.assign(s, ga, member, role.id, "organisation"))
    before = await grantor_for(setup, member)
    assert before.perms.has("identity.account.read")
    await _run(setup, lambda s: service.update_role(s, ga, role.id, None, set()))
    after = await grantor_for(setup, member)
    # front_desk itself still grants identity.account.read; the custom role no longer adds it.
    async with unit_of_work() as s:
        await apply_tenant(s, setup.org_id)
        fresh = await permissions.compute(s, member)
    assert after.perms.codes == fresh.codes
    account = await get_account(setup, member)
    assert account.perm_version >= 3


async def test_mfa_role_makes_account_require_mfa() -> None:
    setup = await make_org_setup()
    member = await make_member(setup, "accountant", "schools", [setup.jaipur])
    assert (await get_account(setup, member)).mfa_required is True
