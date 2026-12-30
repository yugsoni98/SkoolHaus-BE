"""An organisation with two schools, its role templates and a few staff, committed."""

import uuid
from dataclasses import dataclass

from sqlalchemy import select

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.modules.registry import ModuleRegistry, discover
from app.modules.access import permissions
from app.modules.access.bootstrap import bootstrap_organisation
from app.modules.access.models import Role
from app.modules.access.permissions import Effective
from app.modules.access.service import Grantor, assign, sync_permissions
from app.modules.identity.accounts import NewAccount, create_account
from app.modules.identity.models import UserAccount
from app.modules.platform import service as platform
from tests.identity_helpers import random_phone


@dataclass
class OrgSetup:
    org_id: uuid.UUID
    jaipur: uuid.UUID
    ajmer: uuid.UUID
    owner_id: uuid.UUID
    roles: dict[str, uuid.UUID]


async def sync_all() -> None:
    from app.core.config import get_settings

    async with unit_of_work() as s:
        registry = ModuleRegistry(discover(get_settings().enabled_modules))
        from app.core.modules.catalogue import sync_catalogue

        await sync_catalogue(s, registry)
        await sync_permissions(s, registry)
        await platform.sync_lists(s)


async def make_org_setup() -> OrgSetup:
    await sync_all()
    async with unit_of_work() as s:
        org = await platform.create_organisation(s, "Trust", "trust")
        j = await platform.create_school(s, org.id, "Jaipur", "J1")
        a = await platform.create_school(s, org.id, "Ajmer", "A1")
        owner, _ = await bootstrap_organisation(
            s, org.id, NewAccount("Owner", "staff", phone=random_phone())
        )
        await apply_tenant(s, org.id)
        roles = {
            r.template_key: r.id
            for r in (await s.execute(select(Role))).scalars()
            if r.template_key
        }
    return OrgSetup(org.id, j.id, a.id, owner.id, roles)


async def make_member(
    setup: OrgSetup,
    template: str,
    scope_type: str = "organisation",
    schools: list[uuid.UUID] | None = None,
) -> uuid.UUID:
    async with unit_of_work() as s:
        await apply_tenant(s, setup.org_id)
        with tenant_scope(TenantContext(org_id=setup.org_id)):
            acct = await create_account(
                s, setup.org_id, NewAccount("Member", "staff", phone=random_phone())
            )
            acct.status = "active"
            system = Grantor(None, setup.org_id, Effective(), system=True)
            await assign(s, system, acct.id, setup.roles[template], scope_type, schools)
    return acct.id


async def grantor_for(setup: OrgSetup, account_id: uuid.UUID) -> Grantor:
    async with unit_of_work() as s:
        await apply_tenant(s, setup.org_id)
        eff = await permissions.effective(s, setup.org_id, account_id)
    return Grantor(account_id, setup.org_id, eff)


async def get_account(setup: OrgSetup, account_id: uuid.UUID) -> UserAccount:
    async with unit_of_work() as s:
        await apply_tenant(s, setup.org_id)
        acct = await s.get(UserAccount, account_id)
        assert acct is not None
        return acct


async def switch_on(org_id: uuid.UUID, school_id: uuid.UUID, *modules: str) -> None:
    """Switch modules on for a school, as the SkoolHaus team does from its console."""
    from app.core.config import get_settings
    from app.core.modules.registry import ModuleRegistry, discover
    from app.modules.platform.service import set_module

    registry = ModuleRegistry(discover(get_settings().enabled_modules))
    async with unit_of_work() as s:
        for key in modules:
            await set_module(s, registry, org_id, school_id, key, True)
