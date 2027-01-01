"""Access tokens (signed, 15 minutes) and refresh tokens (opaque, stored hashed)."""

import base64
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from app.core.config import get_settings
from app.core.http.errors import NotAuthenticated
from app.modules.identity.keys import key_ring

AUDIENCE = "skoolhaus-api"


@dataclass(frozen=True)
class AccessClaims:
    account_id: uuid.UUID
    org_id: uuid.UUID
    session_id: uuid.UUID
    kind: str
    perm_version: int
    impersonated_by: uuid.UUID | None
    issued_at: datetime
    mfa_setup_only: bool = False
    support_write: bool = False  # a support session that may change things


def issue_access_token(
    *,
    account_id: uuid.UUID,
    org_id: uuid.UUID,
    session_id: uuid.UUID,
    kind: str,
    perm_version: int,
    impersonated_by: uuid.UUID | None = None,
    expires_at: datetime | None = None,
    mfa_setup_only: bool = False,
    support_write: bool = False,
) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    exp = now + timedelta(minutes=s.access_token_minutes)
    if expires_at is not None:
        exp = min(exp, expires_at)
    claims: dict[str, Any] = {
        "sub": str(account_id),
        "org": str(org_id),
        "sid": str(session_id),
        "kind": kind,
        "pv": perm_version,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "iss": s.jwt_issuer,
        "aud": AUDIENCE,
    }
    if impersonated_by:
        claims["imp"] = str(impersonated_by)
    if mfa_setup_only:
        claims["mso"] = True
    if impersonated_by and support_write:
        claims["spw"] = True
    ring = key_ring()
    return jwt.encode(claims, ring.private, algorithm="EdDSA", headers={"kid": ring.kid})


def decode_access_token(token: str) -> AccessClaims:
    ring = key_ring()
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        key = ring.public.get(str(kid))
        if key is None:
            raise NotAuthenticated("Sign in again", code="auth.token_invalid")
        data = jwt.decode(
            token,
            key,
            algorithms=["EdDSA"],
            audience=AUDIENCE,
            issuer=get_settings().jwt_issuer,
            options={"require": ["exp", "iat", "sub", "org", "sid"]},
        )
        return AccessClaims(
            account_id=uuid.UUID(data["sub"]),
            org_id=uuid.UUID(data["org"]),
            session_id=uuid.UUID(data["sid"]),
            kind=str(data.get("kind", "")),
            perm_version=int(data.get("pv", 0)),
            impersonated_by=uuid.UUID(data["imp"]) if data.get("imp") else None,
            issued_at=datetime.fromtimestamp(int(data["iat"]), UTC),
            mfa_setup_only=bool(data.get("mso", False)),
            support_write=bool(data.get("spw", False)),
        )
    except jwt.ExpiredSignatureError as exc:
        raise NotAuthenticated("Your sign-in has expired", code="auth.token_expired") from exc
    except (jwt.InvalidTokenError, ValueError, KeyError) as exc:
        raise NotAuthenticated("Sign in again", code="auth.token_invalid") from exc


def new_refresh_token(org_id: uuid.UUID) -> tuple[str, str]:
    """Returns (token for the client, hash to store). The org id prefix is not secret; it only
    lets refresh find the right tenant before looking the hash up under row-level security."""
    org_part = base64.urlsafe_b64encode(org_id.bytes).decode().rstrip("=")
    token = f"{org_part}.{secrets.token_urlsafe(32)}"
    return token, hash_refresh_token(token)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def org_from_refresh_token(token: str) -> uuid.UUID:
    try:
        org_part = token.split(".", 1)[0]
        return uuid.UUID(bytes=base64.urlsafe_b64decode(org_part + "=" * (-len(org_part) % 4)))
    except ValueError as exc:
        raise NotAuthenticated("Sign in again", code="auth.refresh_invalid") from exc
