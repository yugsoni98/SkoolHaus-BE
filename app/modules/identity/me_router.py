"""/api/v1/me: the caller's own sessions, password and authenticator app."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.errors import Forbidden, NotFound, ValidationFailed
from app.modules.identity import mfa
from app.modules.identity.deps import Claims
from app.modules.identity.invites import set_password
from app.modules.identity.models import AuthSession, Credential, UserAccount
from app.modules.identity.passwords import verify_password
from app.modules.identity.schemas import OkOut
from app.modules.identity.sessions import revoke_all_for_account, revoke_session
from app.modules.identity.tokens import AccessClaims

router = APIRouter()


def _self(**kw: bool) -> Any:
    from app.modules.access.actor import self_only

    return self_only(**kw)


def _setup() -> Any:
    return _self(setup_ok=True, not_in_support=True)


RECENT = timedelta(minutes=10)


class SessionOut(BaseModel):
    id: uuid.UUID
    device_label: str | None
    platform: str | None
    last_ip: str | None
    signed_in_at: datetime
    last_used_at: datetime
    current: bool


class PasswordChangeIn(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


def _truncate_ip(ip: str | None) -> str | None:
    if ip and ip.count(".") == 3:
        return ".".join(ip.split(".")[:3]) + ".0/24"
    return ip


async def _load(db: AsyncSession, claims: AccessClaims) -> UserAccount:
    await apply_tenant(db, claims.org_id)
    account = await db.get(UserAccount, claims.account_id)
    if account is None:
        raise NotFound()
    return account


async def _require_recent(db: AsyncSession, claims: AccessClaims) -> None:
    sess = await db.get(AuthSession, claims.session_id)
    if sess is None or datetime.now(UTC) - sess.signed_in_at > RECENT:
        raise Forbidden("Sign in again to change this", code="auth.recent_sign_in_required")


def _no_impersonation(claims: AccessClaims) -> None:
    if claims.impersonated_by is not None:
        raise Forbidden("Not allowed while supporting a school", code="auth.not_during_support")


@router.get("/sessions", response_model=list[SessionOut], dependencies=[_self()])
async def my_sessions(claims: Claims) -> list[SessionOut]:
    async with unit_of_work() as db:
        await apply_tenant(db, claims.org_id)
        rows = (
            (
                await db.execute(
                    select(AuthSession)
                    .where(
                        AuthSession.account_id == claims.account_id,
                        AuthSession.revoked_at.is_(None),
                        AuthSession.absolute_expires_at > datetime.now(UTC),
                    )
                    .order_by(AuthSession.last_used_at.desc())
                )
            )
            .scalars()
            .all()
        )
        return [
            SessionOut(
                id=s.id,
                device_label=s.device_label,
                platform=s.platform,
                last_ip=_truncate_ip(s.last_ip),
                signed_in_at=s.signed_in_at,
                last_used_at=s.last_used_at,
                current=s.id == claims.session_id,
            )
            for s in rows
        ]


@router.delete("/sessions/{session_id}", response_model=OkOut, dependencies=[_self()])
async def end_session(session_id: uuid.UUID, claims: Claims) -> OkOut:
    async with unit_of_work() as db:
        await apply_tenant(db, claims.org_id)
        sess = await db.get(AuthSession, session_id)
        if sess is None or sess.account_id != claims.account_id:
            raise NotFound()
        await revoke_session(db, session_id, "ended_by_user")
    return OkOut()


@router.post("/password", response_model=OkOut, dependencies=[_self(not_in_support=True)])
async def change_password(body: PasswordChangeIn, claims: Claims) -> OkOut:
    _no_impersonation(claims)
    async with unit_of_work() as db:
        account = await _load(db, claims)
        with tenant_scope(TenantContext(org_id=claims.org_id, user_id=claims.account_id)):
            cred = (
                await db.execute(
                    select(Credential).where(
                        Credential.account_id == account.id, Credential.type == "password"
                    )
                )
            ).scalar_one_or_none()
            if cred is None or not verify_password(cred.secret, body.current_password):
                raise ValidationFailed(
                    "The current password is wrong", code="password.current_wrong"
                )
            await set_password(db, account, body.new_password)
            await revoke_all_for_account(
                db, account.id, "password_changed", except_session=claims.session_id
            )
    return OkOut()


@router.post("/mfa/totp", response_model=TotpSetupOut, dependencies=[_setup()])
async def totp_setup(claims: Claims) -> TotpSetupOut:
    _no_impersonation(claims)
    async with unit_of_work() as db:
        account = await _load(db, claims)
        if not claims.mfa_setup_only:
            await _require_recent(db, claims)
        with tenant_scope(TenantContext(org_id=claims.org_id, user_id=claims.account_id)):
            secret, uri = await mfa.begin_setup(db, account, label=str(account.id)[:8])
    return TotpSetupOut(secret=secret, otpauth_uri=uri)


@router.post("/mfa/totp/confirm", response_model=RecoveryCodesOut, dependencies=[_setup()])
async def totp_confirm(body: CodeIn, claims: Claims) -> RecoveryCodesOut:
    _no_impersonation(claims)
    async with unit_of_work() as db:
        account = await _load(db, claims)
        with tenant_scope(TenantContext(org_id=claims.org_id, user_id=claims.account_id)):
            codes = await mfa.confirm_setup(db, account, body.code)
    return RecoveryCodesOut(recovery_codes=codes)


@router.delete("/mfa/totp", response_model=OkOut, dependencies=[_self(not_in_support=True)])
async def totp_remove(claims: Claims) -> OkOut:
    _no_impersonation(claims)
    async with unit_of_work() as db:
        account = await _load(db, claims)
        await _require_recent(db, claims)
        with tenant_scope(TenantContext(org_id=claims.org_id, user_id=claims.account_id)):
            await mfa.remove(db, account)
    return OkOut()
