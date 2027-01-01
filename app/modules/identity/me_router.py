"""/api/v1/me: the caller's own sessions, password and authenticator app.

Setting up the authenticator (POST /me/mfa/totp, then /me/mfa/totp/confirm):
- Signed in normally: needs a sign-in in the last 10 minutes (auth.recent_sign_in_required).
- A sign-in that may only set up MFA (the role requires it) must also prove the account's
  phone or email: POST /me/mfa/totp/code sends a code, then POST /me/mfa/totp with
  {challenge_id, code}. Without it the answer is 403 auth.mfa_setup_code_required. A
  sign-in within 30 minutes of accepting the invite needs no code.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ratelimit
from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.errors import Forbidden, NotFound, ValidationFailed
from app.core.redis import get_redis
from app.modules.identity import mfa
from app.modules.identity.deps import Claims
from app.modules.identity.invites import set_password
from app.modules.identity.models import AuthSession, Credential, LoginIdentity, Person, UserAccount
from app.modules.identity.otp import create_challenge, verify_challenge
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
# A sign-in right after accepting the invite (which proved the phone or email) may set up
# the authenticator without another code.
INVITE_PROOF = timedelta(minutes=30)
SETUP_PROOF_SECONDS = 30 * 60
SETUP_PURPOSE = "mfa_setup"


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


class TotpSetupIn(BaseModel):
    """The one-time code sent to the account's own phone or email, when the server asks."""

    challenge_id: uuid.UUID | None = None
    code: str | None = Field(default=None, min_length=6, max_length=6)


class SetupCodeOut(BaseModel):
    challenge_id: uuid.UUID
    sent_to: str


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


def _mask(identity: LoginIdentity) -> str:
    if identity.kind == "email":
        name, _, domain = identity.identifier.partition("@")
        return f"{name[:1]}***@{domain}"
    return f"******{identity.identifier[-4:]}"


def _proof_key(session_id: uuid.UUID) -> str:
    return f"mfa_setup_proved:{session_id}"


async def _verified_contact(db: AsyncSession, account_id: uuid.UUID) -> LoginIdentity:
    rows = (
        (
            await db.execute(
                select(LoginIdentity).where(
                    LoginIdentity.account_id == account_id, LoginIdentity.verified.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        raise Forbidden(
            "Your phone or email isn't confirmed yet. Ask your school to send your invite again.",
            code="auth.mfa_setup_no_contact",
        )
    return sorted(rows, key=lambda i: i.kind != "phone")[0]


async def _require_setup_proof(
    db: AsyncSession, claims: AccessClaims, account: UserAccount, body: TotpSetupIn | None
) -> None:
    """A sign-in that may only set up an authenticator proved the password, nothing more,
    so it must also prove the account's own phone or email before adding one."""
    sess = await db.get(AuthSession, claims.session_id)
    accepted = account.invite_accepted_at
    if (
        sess is not None
        and accepted is not None
        and sess.signed_in_at >= accepted
        and datetime.now(UTC) - accepted <= INVITE_PROOF
    ):
        return
    if await get_redis().exists(_proof_key(claims.session_id)):
        return
    if body is None or body.challenge_id is None or not body.code:
        raise Forbidden(
            "Enter the code we send to your phone or email to set up your authenticator",
            code="auth.mfa_setup_code_required",
        )
    payload = await verify_challenge(db, body.challenge_id, body.code, SETUP_PURPOSE)
    if payload.get("account_id") != str(account.id) or payload.get("session_id") != str(
        claims.session_id
    ):
        raise ValidationFailed("The code is wrong or has expired", code="auth.code_invalid")
    await get_redis().set(_proof_key(claims.session_id), "1", ex=SETUP_PROOF_SECONDS)


@router.post("/mfa/totp/code", response_model=SetupCodeOut, dependencies=[_setup()])
async def totp_setup_code(claims: Claims) -> SetupCodeOut:
    """Send a one-time code to the account's own confirmed phone or email, to prove it's
    them before an authenticator is added."""
    _no_impersonation(claims)
    await ratelimit.hit(f"rl:mfa_setup_code:{claims.account_id}", 5, 15 * 60)
    async with unit_of_work() as db:
        account = await _load(db, claims)
        contact = await _verified_contact(db, account.id)
        person = await db.get(Person, account.person_id)
        cid = await create_challenge(
            db,
            SETUP_PURPOSE,
            contact.identifier,
            {"account_id": str(account.id), "session_id": str(claims.session_id)},
            language=person.preferred_language if person else "en",
        )
    return SetupCodeOut(challenge_id=cid, sent_to=_mask(contact))


@router.post("/mfa/totp", response_model=TotpSetupOut, dependencies=[_setup()])
async def totp_setup(claims: Claims, body: TotpSetupIn | None = None) -> TotpSetupOut:
    _no_impersonation(claims)
    async with unit_of_work() as db:
        account = await _load(db, claims)
        if claims.mfa_setup_only:
            await _require_setup_proof(db, claims, account, body)
        else:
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
