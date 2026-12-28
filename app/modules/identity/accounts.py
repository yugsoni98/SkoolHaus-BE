"""Creating people and accounts. Accounts start as invited, with no password."""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.db.tenant import TenantContext, apply_tenant, maybe_tenant, tenant_scope
from app.core.events.outbox import emit
from app.core.http.errors import ValidationFailed
from app.modules.identity.models import LoginIdentity, Person, UserAccount
from app.modules.identity.normalise import normalise_email, normalise_phone

ACCOUNT_KINDS = ("staff", "guardian", "student")


@dataclass(frozen=True)
class NewAccount:
    first_name: str
    kind: str
    phone: str | None = None
    email: str | None = None
    last_name: str | None = None
    middle_name: str | None = None
    preferred_language: str = "en"
    mfa_required: bool = False
    person_id: uuid.UUID | None = None  # an existing person, such as a guardian on record


async def create_account(
    session: AsyncSession, org_id: uuid.UUID, new: NewAccount, created_by: uuid.UUID | None = None
) -> UserAccount:
    if new.kind not in ACCOUNT_KINDS:
        raise ValidationFailed("kind must be staff, guardian or student")
    if not new.phone and not new.email:
        raise ValidationFailed("a phone number or email is required")
    identities: list[tuple[str, str]] = []
    if new.phone:
        identities.append(("phone", normalise_phone(new.phone)))
    if new.email:
        identities.append(("email", normalise_email(new.email)))

    ctx = maybe_tenant()
    if ctx is None or ctx.org_id != org_id:
        await apply_tenant(session, org_id)
    with tenant_scope(TenantContext(org_id=org_id, user_id=created_by)):
        existing = await session.get(Person, new.person_id) if new.person_id else None
        person = existing or Person(
            id=uuid7(),
            org_id=org_id,
            first_name=new.first_name,
            middle_name=new.middle_name,
            last_name=new.last_name,
            preferred_language=new.preferred_language,
            created_by=created_by,
        )
        account = UserAccount(
            id=uuid7(),
            org_id=org_id,
            person_id=person.id,
            kind=new.kind,
            status="invited",
            mfa_required=new.mfa_required,
            perm_version=1,
            created_by=created_by,
        )
        if existing is None:
            session.add(person)
            await session.flush()
        session.add(account)
        await session.flush()
        for kind, identifier in identities:
            session.add(
                LoginIdentity(
                    id=uuid7(),
                    org_id=org_id,
                    account_id=account.id,
                    kind=kind,
                    identifier=identifier,
                    verified=False,
                )
            )
        await session.flush()
        await emit(session, "identity.account.invited", {"account_id": str(account.id)})
    return account
