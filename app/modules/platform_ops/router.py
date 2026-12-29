"""/api/v1/platform-ops: support staff sign-in and impersonation. School tokens never work
here, and operator tokens never work on school routes (different audience)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.core.db.session import unit_of_work
from app.core.http.errors import NotAuthenticated
from app.modules.identity.http import client_info
from app.modules.identity.sessions import is_revoked
from app.modules.platform_ops import service
from app.modules.platform_ops.models import PlatformOperator

router = APIRouter()


async def get_operator(request: Request) -> service.OperatorClaims:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise NotAuthenticated()
    claims = service.decode_operator_token(token)
    if await is_revoked(claims.session_id):
        raise NotAuthenticated("You have been signed out", code="auth.session_revoked")
    if not service.ip_allowed(request.client.host if request.client else None):
        raise NotAuthenticated("Sign in from a SkoolHaus support network", code="ops.ip_refused")
    return claims


get_operator.__skoolhaus_guard__ = True  # type: ignore[attr-defined]
Operator = Annotated[service.OperatorClaims, Depends(get_operator)]


class OperatorLoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)
    code: str = Field(min_length=6, max_length=6)


class OperatorTokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int


class ImpersonationIn(BaseModel):
    org_id: uuid.UUID
    account_id: uuid.UUID
    reason: str = Field(min_length=20, max_length=500)
    minutes: int = Field(ge=15, le=60)
    second_operator_email: str | None = Field(default=None, max_length=254)
    second_operator_code: str | None = Field(default=None, min_length=6, max_length=6)


class ImpersonationOut(BaseModel):
    session_id: uuid.UUID
    access_token: str
    expires_at: datetime


class OkOut(BaseModel):
    ok: bool = True


@router.post("/auth/login", response_model=OperatorTokenOut)
async def operator_login(body: OperatorLoginIn, request: Request) -> OperatorTokenOut:
    async with unit_of_work() as db:
        op = await service.operator_sign_in(
            db, body.email, body.password, body.code, client_info(request).ip
        )
        token, expires_in = service.issue_operator_token(op)
    return OperatorTokenOut(access_token=token, expires_in=expires_in)


async def _operator(db: object, claims: service.OperatorClaims) -> PlatformOperator:
    return await service.active_operator(db, claims.operator_id)  # type: ignore[arg-type]


@router.post("/impersonations", response_model=ImpersonationOut, status_code=201)
async def start(body: ImpersonationIn, claims: Operator, request: Request) -> ImpersonationOut:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        tokens = await service.start_impersonation(
            db,
            op,
            service.ImpersonationRequest(
                body.org_id,
                body.account_id,
                body.reason,
                body.minutes,
                body.second_operator_email,
                body.second_operator_code,
            ),
            client_info(request),
        )
    return ImpersonationOut(
        session_id=tokens.session_id,
        access_token=tokens.access_token,
        expires_at=datetime.now(UTC) + timedelta(minutes=body.minutes),
    )


@router.delete("/impersonations/{session_id}", response_model=OkOut)
async def end(session_id: uuid.UUID, org_id: uuid.UUID, claims: Operator) -> OkOut:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        await service.end_impersonation(db, op, org_id, session_id)
    return OkOut()
