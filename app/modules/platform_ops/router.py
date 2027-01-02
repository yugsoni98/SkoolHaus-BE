"""/api/v1/platform-ops: the SkoolHaus team's sign-in, support sessions and console for
onboarding, schools, modules, pausing and offboarding. School tokens never work here, and
operator tokens never work on school routes (different audience).

Support sessions (POST /impersonations, ended with DELETE /impersonations/{session_id}):
- Body: org_id, account_id, reason (20+ characters), minutes (15 to 60), and optionally
  second_operator_email + second_operator_code, write + write_reason.
- The session is read-only: anything but GET, HEAD and OPTIONS is refused with 403
  auth.support_read_only, and sensitive permissions (full Aadhaar, health, refunds,
  gateway keys) are left out. Passwords, MFA and roles can't be changed in any session.
- write: true opens a session that may change things. Only operators with the "admin"
  role may ask (403 ops.write_needs_admin), with a write_reason of 20+ characters
  (422 ops.write_reason_short).
- An organisation owner's account, or any account when the organisation has switched
  support off, needs a second active operator to approve with their authenticator code
  (403 ops.owner_needs_second_operator or ops.support_access_off; a wrong or own
  approval is 403 ops.second_operator_invalid).
- Operators are made with `python -m app.cli create-operator --role support|admin`.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.core.db.session import unit_of_work
from app.core.http.errors import NotAuthenticated
from app.core.text import Clean, CleanOrNone
from app.modules.identity.http import client_info
from app.modules.identity.sessions import is_revoked
from app.modules.platform_ops import console, failed_jobs, service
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
    write: bool = False
    write_reason: str | None = Field(default=None, max_length=500)


class ImpersonationOut(BaseModel):
    session_id: uuid.UUID
    access_token: str
    expires_at: datetime
    write: bool = False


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
                body.write,
                body.write_reason,
            ),
            client_info(request),
        )
    return ImpersonationOut(
        session_id=tokens.session_id,
        access_token=tokens.access_token,
        expires_at=datetime.now(UTC) + timedelta(minutes=body.minutes),
        write=body.write,
    )


@router.delete("/impersonations/{session_id}", response_model=OkOut)
async def end(session_id: uuid.UUID, org_id: uuid.UUID, claims: Operator) -> OkOut:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        await service.end_impersonation(db, op, org_id, session_id)
    return OkOut()


# The console: onboarding, schools, modules, pausing and offboarding -----------------


@router.get("/me")
async def me(claims: Operator) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        return {"id": str(op.id), "email": op.email, "name": op.name, "role": op.role}


@router.get("/organisations")
async def organisations(
    claims: Operator,
    status: Literal["active", "suspended", "offboarded"] | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    async with unit_of_work() as db:
        await _operator(db, claims)
        return {"items": await console.list_tenants(db, status, q)}


class SchoolIn(BaseModel):
    name: Annotated[str, Clean, Field(min_length=2, max_length=150)]
    code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9_-]+$")
    udise_code: str | None = Field(default=None, pattern=r"^\d{11}$")


class OwnerIn(BaseModel):
    first_name: Annotated[str, Clean, Field(min_length=1, max_length=100)]
    last_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=20)


class OnboardIn(BaseModel):
    name: Annotated[str, Clean, Field(min_length=2, max_length=150)]
    kind: Literal["single_school", "trust"] = "single_school"
    schools: list[SchoolIn] = Field(min_length=1, max_length=50)
    owner: OwnerIn
    modules: list[str] = Field(default_factory=list, max_length=20)


@router.post("/organisations", status_code=201)
async def onboard(body: OnboardIn, claims: Operator, request: Request) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        return await console.onboard(
            db,
            request.app.state.registry,
            op,
            console.Onboarding(
                name=body.name.strip(),
                kind="trust" if len(body.schools) > 1 else body.kind,
                schools=[
                    console.NewSchool(s.name.strip(), s.code, s.udise_code) for s in body.schools
                ],
                owner_first_name=body.owner.first_name.strip(),
                owner_last_name=(body.owner.last_name or "").strip() or None,
                owner_email=(body.owner.email or "").strip() or None,
                owner_phone=(body.owner.phone or "").strip() or None,
                modules=body.modules,
            ),
        )


@router.get("/organisations/{org_id}")
async def organisation(org_id: uuid.UUID, claims: Operator, request: Request) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        out = await console.detail(db, request.app.state.registry, org_id)
        await console.record(
            db, op, "platform.organisation.viewed", org_id=org_id, target_type="organisation",
            target_id=org_id, in_org_log=False,
        )  # fmt: skip
        return out


class NewSchoolIn(SchoolIn):
    modules: list[str] = Field(default_factory=list, max_length=20)


@router.post("/organisations/{org_id}/schools", status_code=201)
async def add_school(
    org_id: uuid.UUID, body: NewSchoolIn, claims: Operator, request: Request
) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        return await console.add_school(
            db,
            request.app.state.registry,
            op,
            org_id,
            console.NewSchool(body.name.strip(), body.code, body.udise_code),
            body.modules,
        )


class ModuleSwitchIn(BaseModel):
    enabled: bool


@router.put("/organisations/{org_id}/schools/{school_id}/modules/{module_key}")
async def switch_module(
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    module_key: str,
    body: ModuleSwitchIn,
    claims: Operator,
    request: Request,
) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        return await console.switch_module(
            db, request.app.state.registry, op, org_id, school_id, module_key, body.enabled
        )


class StatusIn(BaseModel):
    reason: str = Field(min_length=10, max_length=500)
    confirm_name: Annotated[str | None, CleanOrNone] = Field(default=None, max_length=150)


@router.post("/organisations/{org_id}/{move}")
async def change_status(
    org_id: uuid.UUID,
    move: Literal["suspend", "reactivate", "offboard"],
    body: StatusIn,
    claims: Operator,
) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        return await console.change_status(db, op, org_id, move, body.reason, body.confirm_name)


@router.post("/organisations/{org_id}/owners/{account_id}/invite")
async def resend_invite(
    org_id: uuid.UUID, account_id: uuid.UUID, claims: Operator
) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        return await console.resend_owner_invite(db, op, org_id, account_id)


@router.get("/events")
async def activity(
    claims: Operator, org_id: uuid.UUID | None = None, limit: int = 100
) -> dict[str, Any]:
    async with unit_of_work() as db:
        await _operator(db, claims)
        return {"items": await console.events(db, org_id, limit)}


@router.get("/security-log")
async def security_log(
    claims: Operator,
    kind: str | None = Query(None, max_length=40),
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: str | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    """Failed sign-ins for unknown people and the team's own sign-ins, for the console's
    Activity view. Reading it is recorded in the team's activity log."""
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        out = await console.security_log(
            db, kind=kind, since=since, until=until, cursor=cursor, limit=limit
        )
        await console.record(
            db,
            op,
            "platform.security_log.viewed",
            details={"kind": kind, "rows": len(out["items"])},
            in_org_log=False,
        )
        return out


# Failed background jobs ------------------------------------------------------------------


@router.get("/failed-jobs")
async def failed_jobs_list(
    claims: Operator, state: Literal["open", "retried", "dismissed", "all"] = "open"
) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        out = await failed_jobs.list_failed(db, state)
        await console.record(
            db, op, "platform.failed_jobs.viewed", details={"state": state}, in_org_log=False
        )
        return out


class FailedJobRetryIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class FailedJobDismissIn(BaseModel):
    note: str = Field(min_length=5, max_length=500)


@router.post("/failed-jobs/{dl_id}/retry")
async def failed_job_retry(
    dl_id: uuid.UUID, body: FailedJobRetryIn, claims: Operator
) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        return await failed_jobs.retry(db, op, dl_id, (body.note or "").strip() or None)


@router.post("/failed-jobs/{dl_id}/dismiss")
async def failed_job_dismiss(
    dl_id: uuid.UUID, body: FailedJobDismissIn, claims: Operator
) -> dict[str, Any]:
    async with unit_of_work() as db:
        op = await _operator(db, claims)
        return await failed_jobs.dismiss(db, op, dl_id, body.note.strip())
