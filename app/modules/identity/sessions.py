"""Session families, refresh rotation with reuse detection, and instant revocation."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.db.tenant import apply_tenant
from app.core.events.outbox import emit
from app.core.http.errors import NotAuthenticated
from app.core.redis import get_redis
from app.modules.identity.models import AuthSession, UserAccount
from app.modules.identity.tokens import (
    hash_refresh_token,
    issue_access_token,
    new_refresh_token,
    org_from_refresh_token,
)

# (idle, absolute) per account kind
LIFETIMES: dict[str, tuple[timedelta, timedelta]] = {
    "staff": (timedelta(hours=12), timedelta(days=7)),
    "guardian": (timedelta(days=30), timedelta(days=90)),
    "student": (timedelta(days=30), timedelta(days=90)),
}
REVOKED_TTL_SECONDS = 20 * 60  # longer than an access token lives


@dataclass(frozen=True)
class IssuedTokens:
    access_token: str
    refresh_token: str | None
    session_id: uuid.UUID
    expires_in: int


@dataclass(frozen=True)
class ClientInfo:
    ip: str | None = None
    device_label: str | None = None
    platform: str | None = None


def _revoked_key(session_id: uuid.UUID) -> str:
    return f"revoked_session:{session_id}"


async def mark_revoked(session_ids: list[uuid.UUID]) -> None:
    if not session_ids:
        return
    pipe = get_redis().pipeline()
    for sid in session_ids:
        pipe.set(_revoked_key(sid), "1", ex=REVOKED_TTL_SECONDS)
    await pipe.execute()


async def is_revoked(session_id: uuid.UUID) -> bool:
    return bool(await get_redis().exists(_revoked_key(session_id)))


async def _mfa_setup_only(session: AsyncSession, account: UserAccount) -> bool:
    if not account.mfa_required:
        return False
    from app.modules.identity.totp import totp_credential

    cred = await totp_credential(session, account.id)
    return cred is None or not cred.confirmed


async def _access(session: AsyncSession, account: UserAccount, sess: AuthSession) -> str:
    return issue_access_token(
        account_id=account.id,
        org_id=account.org_id,
        session_id=sess.id,
        kind=account.kind,
        perm_version=account.perm_version,
        impersonated_by=sess.impersonated_by,
        support_write=sess.support_write,
        expires_at=sess.absolute_expires_at,
        # A support session has passed the operator's own authenticator check.
        mfa_setup_only=False if sess.impersonated_by else await _mfa_setup_only(session, account),
    )


async def org_open(session: AsyncSession, org_id: uuid.UUID, *, support: bool = False) -> None:
    """Sign-in and refresh stop while SkoolHaus has suspended or offboarded the organisation.
    A support session may still open a suspended one, to help put it right."""
    from app.core.http.errors import Forbidden
    from app.modules.platform.models import Organisation

    org = await session.get(Organisation, org_id)
    status = org.status if org else "offboarded"
    if status == "active" or (support and status == "suspended"):
        return
    if status == "suspended":
        raise Forbidden(
            "This school's SkoolHaus account is paused. Please contact SkoolHaus.",
            code="auth.org_suspended",
        )
    raise Forbidden("This school no longer uses SkoolHaus.", code="auth.org_offboarded")


async def start_session(
    session: AsyncSession,
    account: UserAccount,
    client: ClientInfo,
    *,
    impersonated_by: uuid.UUID | None = None,
    minutes: int | None = None,
    note: str | None = None,
    support_write: bool = False,
) -> IssuedTokens:
    await org_open(session, account.org_id, support=impersonated_by is not None)
    now = datetime.now(UTC)
    idle, absolute = LIFETIMES[account.kind]
    refresh, refresh_hash = new_refresh_token(account.org_id)
    if impersonated_by is not None:
        # Impersonation: fixed length, no refresh token.
        absolute = timedelta(minutes=minutes or 15)
        idle = absolute
        refresh_hash = None  # type: ignore[assignment]
    sess = AuthSession(
        id=uuid7(),
        org_id=account.org_id,
        account_id=account.id,
        family_id=uuid7(),
        refresh_hash=refresh_hash,
        device_label=client.device_label,
        platform=client.platform,
        first_ip=client.ip,
        last_ip=client.ip,
        signed_in_at=now,
        last_used_at=now,
        idle_expires_at=now + idle,
        absolute_expires_at=now + absolute,
        impersonated_by=impersonated_by,
        support_write=impersonated_by is not None and support_write,
        note=note,
    )
    session.add(sess)
    account.last_sign_in_at = now
    await session.flush()
    await emit(
        session, "identity.session.started", {"session_id": str(sess.id)}, org_id=account.org_id
    )
    from app.modules.audit.writer import audit

    await audit(
        session,
        "auth.support_session_started" if impersonated_by else "auth.signed_in",
        org_id=account.org_id,
        target_type="session",
        target_id=sess.id,
        actor_account_id=impersonated_by or account.id,
        actor_kind="operator" if impersonated_by else account.kind,
        impersonated_by=impersonated_by,
        changes={
            "account_id": str(account.id),
            "platform": client.platform,
            "minutes": minutes,
            "reason": note,
            "write": sess.support_write,
        }
        if impersonated_by
        else {"platform": client.platform},
    )
    access = await _access(session, account, sess)
    expires_in = int(min(timedelta(minutes=15), absolute).total_seconds())
    return IssuedTokens(access, None if impersonated_by else refresh, sess.id, expires_in)


async def rotate(session: AsyncSession, refresh_token: str, client: ClientInfo) -> IssuedTokens:
    org_id = org_from_refresh_token(refresh_token)
    await apply_tenant(session, org_id)
    token_hash = hash_refresh_token(refresh_token)
    invalid = NotAuthenticated("Sign in again", code="auth.refresh_invalid")
    reused = (
        await session.execute(
            select(AuthSession.id, AuthSession.family_id).where(
                AuthSession.previous_refresh_hash == token_hash
            )
        )
    ).one_or_none()
    if reused is not None:
        # Commit the revocation on its own (no lock held here), because this request fails.
        await _revoke_family_committed(org_id, reused[1], reused[0])
        raise NotAuthenticated("Sign in again", code="auth.refresh_reused")
    sess = (
        await session.execute(
            select(AuthSession).where(AuthSession.refresh_hash == token_hash).with_for_update()
        )
    ).scalar_one_or_none()
    if sess is None:
        raise invalid
    now = datetime.now(UTC)
    if (
        sess.revoked_at is not None
        or now >= sess.idle_expires_at
        or now >= sess.absolute_expires_at
    ):
        raise invalid
    account = await session.get(UserAccount, sess.account_id)
    if account is None or account.status != "active":
        raise invalid
    await org_open(session, org_id, support=sess.impersonated_by is not None)
    new_token, new_hash = new_refresh_token(org_id)
    idle, _ = LIFETIMES[account.kind]
    sess.previous_refresh_hash = sess.refresh_hash
    sess.refresh_hash = new_hash
    sess.last_used_at = now
    sess.last_ip = client.ip or sess.last_ip
    sess.idle_expires_at = min(now + idle, sess.absolute_expires_at)
    await session.flush()
    return IssuedTokens(await _access(session, account, sess), new_token, sess.id, 15 * 60)


async def _revoke_family_committed(
    org_id: uuid.UUID, family_id: uuid.UUID, session_id: uuid.UUID
) -> None:
    from app.core.db.engine import get_sessionmaker

    async with get_sessionmaker()() as s, s.begin():
        await apply_tenant(s, org_id)
        await revoke_family(s, family_id, "refresh_reuse")
        await emit(
            s, "identity.session.reuse_detected", {"session_id": str(session_id)}, org_id=org_id
        )
        from app.modules.audit.writer import audit

        await audit(
            s,
            "session.reuse_detected",
            org_id=org_id,
            target_type="session",
            target_id=session_id,
            actor_kind="system",
            changes={"family_id": str(family_id)},
        )


async def revoke_family(session: AsyncSession, family_id: uuid.UUID, reason: str) -> None:
    ids = (
        (
            await session.execute(
                update(AuthSession)
                .where(AuthSession.family_id == family_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC), revoked_reason=reason)
                .returning(AuthSession.id)
            )
        )
        .scalars()
        .all()
    )
    await mark_revoked(list(ids))


async def _audit_signed_out(
    session: AsyncSession, rows: list[Any], reason: str, everywhere: bool = False
) -> None:
    from app.modules.audit.writer import audit

    if not rows:
        return
    _, org_id, account_id = rows[0]
    await audit(
        session,
        "auth.signed_out_everywhere" if everywhere else "auth.signed_out",
        org_id=org_id,
        target_type="account",
        target_id=account_id,
        changes={"reason": reason, "sessions": len(rows)},
    )


async def revoke_session(session: AsyncSession, session_id: uuid.UUID, reason: str) -> bool:
    rows = list(
        (
            await session.execute(
                update(AuthSession)
                .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC), revoked_reason=reason)
                .returning(AuthSession.id, AuthSession.org_id, AuthSession.account_id)
            )
        ).all()
    )
    await mark_revoked([r[0] for r in rows])
    await _audit_signed_out(session, rows, reason)
    return bool(rows)


async def revoke_all_for_org(session: AsyncSession, org_id: uuid.UUID, reason: str) -> int:
    """Sign everyone in an organisation out, on every device."""
    await apply_tenant(session, org_id)
    rows = list(
        (
            await session.execute(
                update(AuthSession)
                .where(AuthSession.org_id == org_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC), revoked_reason=reason)
                .returning(AuthSession.id, AuthSession.org_id, AuthSession.account_id)
            )
        ).all()
    )
    await mark_revoked([r[0] for r in rows])
    return len(rows)


async def revoke_all_for_account(
    session: AsyncSession,
    account_id: uuid.UUID,
    reason: str,
    except_session: uuid.UUID | None = None,
) -> int:
    stmt = (
        update(AuthSession)
        .where(AuthSession.account_id == account_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC), revoked_reason=reason)
        .returning(AuthSession.id, AuthSession.org_id, AuthSession.account_id)
    )
    if except_session is not None:
        stmt = stmt.where(AuthSession.id != except_session)
    rows = list((await session.execute(stmt)).all())
    await mark_revoked([r[0] for r in rows])
    await _audit_signed_out(session, rows, reason, everywhere=True)
    return len(rows)
