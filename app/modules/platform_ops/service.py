"""Operator sign-in and time-boxed impersonation.

Operators sign in with password and authenticator, always. They see inside a school only by
starting an impersonation: a session for one account, 15 to 60 minutes, no refresh token,
with a written reason, recorded in that organisation's own audit log. Support sessions are
read-only and never show sensitive details; only an "admin" operator may open one with
write access, giving a reason for it. An owner's account needs a second operator's approval.
"""

import ipaddress
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ratelimit
from app.core.config import get_settings
from app.core.db.ids import uuid7
from app.core.db.tenant import apply_tenant
from app.core.http.errors import Conflict, Forbidden, NotAuthenticated, NotFound, ValidationFailed
from app.modules.audit.writer import audit, security_event
from app.modules.identity import totp
from app.modules.identity.keys import key_ring
from app.modules.identity.models import AuthSession, UserAccount
from app.modules.identity.normalise import normalise_email
from app.modules.identity.passwords import (
    burn_time,
    check_password_rules,
    hash_password,
    verify_password,
)
from app.modules.identity.sessions import ClientInfo, IssuedTokens, revoke_session, start_session
from app.modules.platform.models import Organisation
from app.modules.platform_ops.models import PlatformOperator

OPS_AUDIENCE = "skoolhaus-ops"
LOGIN_FAILED = "Those details don't match"
WINDOW_15M = 15 * 60
OPERATOR_ROLES = ("support", "admin")


@dataclass(frozen=True)
class OperatorClaims:
    operator_id: uuid.UUID
    session_id: uuid.UUID


def ip_allowed(ip: str | None) -> bool:
    nets = get_settings().platform_ops_ip_allowlist
    if not nets:
        return True  # local and test; production refuses to start without a list
    if ip is None:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(n, strict=False) for n in nets)


def issue_operator_token(operator: PlatformOperator) -> tuple[str, int]:
    s = get_settings()
    now = datetime.now(UTC)
    minutes = s.operator_token_minutes
    claims: dict[str, Any] = {
        "sub": str(operator.id),
        "sid": str(uuid7()),
        "kind": "operator",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=minutes)).timestamp()),
        "iss": s.jwt_issuer,
        "aud": OPS_AUDIENCE,
    }
    ring = key_ring()
    token = jwt.encode(claims, ring.private, algorithm="EdDSA", headers={"kid": ring.kid})
    return token, minutes * 60


def decode_operator_token(token: str) -> OperatorClaims:
    ring = key_ring()
    try:
        key = ring.public.get(str(jwt.get_unverified_header(token).get("kid")))
        if key is None:
            raise NotAuthenticated("Sign in again", code="auth.token_invalid")
        data = jwt.decode(
            token,
            key,
            algorithms=["EdDSA"],
            audience=OPS_AUDIENCE,
            issuer=get_settings().jwt_issuer,
            options={"require": ["exp", "iat", "sub", "sid"]},
        )
        if data.get("kind") != "operator":
            raise NotAuthenticated("Sign in again", code="auth.token_invalid")
        return OperatorClaims(uuid.UUID(data["sub"]), uuid.UUID(data["sid"]))
    except jwt.ExpiredSignatureError as exc:
        raise NotAuthenticated("Your sign-in has expired", code="auth.token_expired") from exc
    except (jwt.InvalidTokenError, ValueError, KeyError) as exc:
        raise NotAuthenticated("Sign in again", code="auth.token_invalid") from exc


async def _check_code(db: AsyncSession, op: PlatformOperator, code: str) -> bool:
    step = totp.matching_step(totp.decrypt_secret(op.totp_secret), code)
    if step is None or (op.last_totp_step is not None and step <= op.last_totp_step):
        return False
    op.last_totp_step = step
    await db.flush()
    return True


async def create_operator(
    db: AsyncSession, email: str, name: str, password: str, role: str = "support"
) -> tuple[PlatformOperator, str]:
    """Returns the operator and its authenticator secret, shown once. Operators are
    "support" (read-only support sessions) unless made "admin"."""
    if role not in OPERATOR_ROLES:
        raise ValidationFailed("Operator role must be support or admin", code="ops.role_invalid")
    email = normalise_email(email)
    check_password_rules(password, identifiers=(email,))
    secret = totp.new_secret()
    op = PlatformOperator(
        id=uuid7(),
        email=email,
        name=name,
        password_hash=hash_password(password),
        totp_secret=totp.encrypt_secret(secret),
        role=role,
    )
    db.add(op)
    await db.flush()
    return op, secret


async def operator_sign_in(
    db: AsyncSession, email: str, password: str, code: str, ip: str | None
) -> PlatformOperator:
    if not ip_allowed(ip):
        await security_event("operator_sign_in_refused_ip", email)
        raise Forbidden("Sign in from a SkoolHaus support network", code="ops.ip_refused")
    email = normalise_email(email)
    fail_key = f"rl:ops_fail:{email}"
    await ratelimit.check(fail_key, 5, WINDOW_15M)
    if ip:
        await ratelimit.hit(f"rl:ops_ip:{ip}", 30, WINDOW_15M)
    op = (
        await db.execute(select(PlatformOperator).where(PlatformOperator.email == email))
    ).scalar_one_or_none()
    ok = False
    if op is None or op.status != "active":
        burn_time()
    elif verify_password(op.password_hash, password):
        ok = await _check_code(db, op, code)
    if not ok or op is None:
        await ratelimit.record(fail_key, WINDOW_15M)
        await security_event("operator_sign_in_failed", email)
        raise NotAuthenticated(LOGIN_FAILED, code="auth.login_failed")
    await ratelimit.clear(fail_key)
    op.last_sign_in_at = datetime.now(UTC)
    await security_event("operator_signed_in", email, {"operator_id": str(op.id)})
    return op


async def active_operator(db: AsyncSession, operator_id: uuid.UUID) -> PlatformOperator:
    op = await db.get(PlatformOperator, operator_id)
    if op is None or op.status != "active":
        raise NotAuthenticated("Sign in again", code="auth.token_invalid")
    return op


@dataclass(frozen=True)
class ImpersonationRequest:
    org_id: uuid.UUID
    account_id: uuid.UUID
    reason: str
    minutes: int
    second_operator_email: str | None = None
    second_operator_code: str | None = None
    write: bool = False  # admin operators only, with a reason of its own
    write_reason: str | None = None


async def _second_operator(
    db: AsyncSession, op: PlatformOperator, req: ImpersonationRequest, refused: Forbidden
) -> PlatformOperator:
    """Break-glass: another active operator approves with their own authenticator code."""
    if not (req.second_operator_email and req.second_operator_code):
        raise refused
    await apply_tenant(db, None)
    second = (
        await db.execute(
            select(PlatformOperator).where(
                PlatformOperator.email == normalise_email(req.second_operator_email)
            )
        )
    ).scalar_one_or_none()
    if (
        second is None
        or second.id == op.id
        or second.status != "active"
        or not await _check_code(db, second, req.second_operator_code)
    ):
        raise Forbidden("A second operator must approve", code="ops.second_operator_invalid")
    await apply_tenant(db, req.org_id)
    return second


async def start_impersonation(
    db: AsyncSession, op: PlatformOperator, req: ImpersonationRequest, client: ClientInfo
) -> IssuedTokens:
    """Support sessions look but don't change anything, unless an admin operator asks for
    write access with its own reason. Seeing an organisation owner's account, or any
    account where the organisation has switched support off, needs a second operator."""
    from app.modules.access.permissions import compute
    from app.modules.access.templates import OWNER

    if len(req.reason.strip()) < 20:
        raise ValidationFailed("Give a reason of at least 20 characters", code="ops.reason_short")
    if not 15 <= req.minutes <= 60:
        raise ValidationFailed("Choose 15 to 60 minutes", code="ops.length_invalid")
    if req.write:
        if op.role != "admin":
            raise Forbidden(
                "Only a SkoolHaus admin operator can change things in a school",
                code="ops.write_needs_admin",
            )
        if len((req.write_reason or "").strip()) < 20:
            raise ValidationFailed(
                "Say in at least 20 characters what you need to change",
                code="ops.write_reason_short",
            )
    await apply_tenant(db, req.org_id)
    org = await db.get(Organisation, req.org_id)
    if org is None:
        raise NotFound(code="platform.organisation_not_found")
    account = await db.get(UserAccount, req.account_id)
    if account is None or account.status != "active":
        raise NotFound(code="identity.account_not_found")
    second: PlatformOperator | None = None
    if not org.allow_support_access:
        # The organisation switched support off.
        second = await _second_operator(
            db,
            op,
            req,
            Forbidden(
                "This organisation has switched off support access", code="ops.support_access_off"
            ),
        )
    elif OWNER in (await compute(db, account.id)).templates:
        second = await _second_operator(
            db,
            op,
            req,
            Forbidden(
                "Supporting an organisation owner needs a second operator's approval",
                code="ops.owner_needs_second_operator",
            ),
        )
    tokens = await start_session(
        db,
        account,
        client,
        impersonated_by=op.id,
        minutes=req.minutes,
        note=req.reason.strip(),
        support_write=req.write,
    )
    await audit(
        db,
        "support.impersonation.started",
        org_id=req.org_id,
        target_type="account",
        target_id=account.id,
        actor_account_id=op.id,
        actor_kind="operator",
        impersonated_by=op.id,
        changes={
            "session_id": str(tokens.session_id),
            "minutes": req.minutes,
            "reason": req.reason.strip(),
            "operator": op.email,
            "operator_role": op.role,
            "write": req.write,
            "write_reason": (req.write_reason or "").strip() or None,
            "break_glass_approver": second.email if second else None,
        },
    )
    return tokens


async def end_impersonation(
    db: AsyncSession, op: PlatformOperator, org_id: uuid.UUID, session_id: uuid.UUID
) -> None:
    await apply_tenant(db, org_id)
    sess = await db.get(AuthSession, session_id)
    if sess is None or sess.impersonated_by != op.id:
        raise NotFound(code="ops.impersonation_not_found")
    if not await revoke_session(db, session_id, "impersonation_ended"):
        raise Conflict("That support session has already ended", code="ops.already_ended")
    await audit(
        db,
        "support.impersonation.ended",
        org_id=org_id,
        target_type="account",
        target_id=sess.account_id,
        actor_account_id=op.id,
        actor_kind="operator",
        impersonated_by=op.id,
        changes={"session_id": str(session_id)},
    )
