"""Invites (first sign-in) and password resets, both by one-time code."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.db.tenant import apply_tenant
from app.core.events.outbox import emit
from app.core.http.errors import NotFound, ValidationFailed
from app.modules.identity.lookup import find_login
from app.modules.identity.models import Credential, LoginIdentity, UserAccount
from app.modules.identity.normalise import normalise_identifier
from app.modules.identity.otp import create_challenge, verify_challenge
from app.modules.identity.passwords import check_password_rules, hash_password
from app.modules.identity.sessions import revoke_all_for_account


async def _identities(session: AsyncSession, account_id: uuid.UUID) -> list[LoginIdentity]:
    rows = await session.execute(
        select(LoginIdentity).where(LoginIdentity.account_id == account_id)
    )
    return sorted(rows.scalars(), key=lambda i: i.kind != "phone")


async def send_invite(session: AsyncSession, account: UserAccount) -> uuid.UUID:
    identities = await _identities(session, account.id)
    if not identities:
        raise ValidationFailed("this account has no phone or email to invite")
    return await create_challenge(
        session,
        "invite",
        identities[0].identifier,
        {"org_id": str(account.org_id), "account_id": str(account.id)},
    )


async def set_password(session: AsyncSession, account: UserAccount, password: str) -> None:
    identities = tuple(i.identifier for i in await _identities(session, account.id))
    check_password_rules(password, identifiers=identities)
    existing = (
        await session.execute(
            select(Credential).where(
                Credential.account_id == account.id, Credential.type == "password"
            )
        )
    ).scalar_one_or_none()
    if existing:
        existing.secret = hash_password(password)
        existing.updated_at = datetime.now(UTC)
    else:
        session.add(
            Credential(
                id=uuid7(),
                org_id=account.org_id,
                account_id=account.id,
                type="password",
                secret=hash_password(password),
                confirmed=True,
            )
        )
    await session.flush()
    from app.modules.audit.writer import audit

    await audit(
        session,
        "auth.password.changed" if existing else "auth.password.set",
        org_id=account.org_id,
        target_type="account",
        target_id=account.id,
    )


async def accept_invite(
    session: AsyncSession, challenge_id: uuid.UUID, code: str, password: str | None
) -> UserAccount:
    payload = await verify_challenge(session, challenge_id, code, "invite")
    await apply_tenant(session, uuid.UUID(payload["org_id"]))
    account = await session.get(UserAccount, uuid.UUID(payload["account_id"]))
    if account is None or account.status not in ("invited", "active"):
        raise NotFound("This invite is no longer valid", code="auth.invite_invalid")
    if account.kind == "staff":
        if not password:
            raise ValidationFailed("Choose a password", code="password.required")
        await set_password(session, account, password)
    account.status = "active"
    account.invite_accepted_at = datetime.now(UTC)
    for identity in await _identities(session, account.id):
        identity.verified = True
    await session.flush()
    await emit(
        session,
        "identity.account.activated",
        {"account_id": str(account.id)},
        org_id=account.org_id,
    )
    return account


async def request_reset(session: AsyncSession, raw_identifier: str) -> uuid.UUID:
    """Always returns a challenge id; a code is sent only if a staff account matches."""
    _, identifier = normalise_identifier(raw_identifier)
    matches = await find_login(session, identifier)
    has_staff = False
    for m in matches:
        await apply_tenant(session, m.org_id)
        acct = await session.get(UserAccount, m.account_id)
        if acct and acct.kind == "staff" and acct.status == "active":
            has_staff = True
    await apply_tenant(session, None)
    return await create_challenge(
        session, "reset", identifier, {"identifier": identifier}, send=has_staff
    )


async def confirm_reset(
    session: AsyncSession, challenge_id: uuid.UUID, code: str, new_password: str
) -> list[UserAccount]:
    payload = await verify_challenge(session, challenge_id, code, "reset")
    changed: list[UserAccount] = []
    for m in await find_login(session, payload["identifier"]):
        await apply_tenant(session, m.org_id)
        acct = await session.get(UserAccount, m.account_id)
        if acct and acct.kind == "staff" and acct.status == "active":
            await set_password(session, acct, new_password)
            await revoke_all_for_account(session, acct.id, "password_reset")
            changed.append(acct)
            await emit(
                session, "identity.password.reset", {"account_id": str(acct.id)}, org_id=acct.org_id
            )
    await apply_tenant(session, None)
    return changed
