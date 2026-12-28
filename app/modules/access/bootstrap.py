"""Set up a new organisation's roles and its first owner, who starts as invited."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.modules.access.permissions import Effective
from app.modules.access.service import Grantor, assign, seed_templates
from app.modules.access.templates import OWNER
from app.modules.identity.accounts import NewAccount, create_account
from app.modules.identity.invites import send_invite
from app.modules.identity.models import UserAccount


async def bootstrap_organisation(
    session: AsyncSession, org_id: uuid.UUID, owner: NewAccount
) -> tuple[UserAccount, uuid.UUID]:
    """Returns the owner account and the invite challenge id."""
    await apply_tenant(session, org_id)
    with tenant_scope(TenantContext(org_id=org_id)):
        roles = await seed_templates(session, org_id)
        account = await create_account(
            session,
            org_id,
            NewAccount(
                first_name=owner.first_name,
                last_name=owner.last_name,
                kind="staff",
                phone=owner.phone,
                email=owner.email,
                mfa_required=True,
            ),
        )
        system = Grantor(account_id=None, org_id=org_id, perms=Effective(), system=True)
        await assign(session, system, account.id, roles[OWNER].id, "organisation")
        challenge = await send_invite(session, account)
        from app.modules.audit.writer import audit

        await audit(
            session,
            "identity.owner.invited",
            org_id=org_id,
            target_type="account",
            target_id=account.id,
            actor_kind="system",
        )
    return account, challenge
