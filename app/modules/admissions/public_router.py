"""/api/v1/public/admissions: the form a parent fills without an account. A phone code comes
first, requests are rate limited by address and phone, and nothing is stored beyond the code
until the code passes."""

import uuid
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ratelimit
from app.core.clock import school_today
from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.errors import NotFound, ValidationFailed
from app.core.modules.registry import ModuleRegistry
from app.modules.admissions import service
from app.modules.admissions.models import AdmissionCycle, SeatPlan
from app.modules.admissions.schemas import OtpIn, PublicApplicationIn
from app.modules.identity.models import OtpChallenge
from app.modules.identity.normalise import normalise_phone
from app.modules.identity.otp import create_challenge, verify_challenge
from app.modules.people.settings import AdmissionsSettings
from app.modules.platform import settings_store
from app.modules.platform.models import School

router = APIRouter()
PURPOSE = "apply"


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def _open_school(db: AsyncSession, org_id: uuid.UUID, school_id: uuid.UUID) -> School:
    await apply_tenant(db, org_id)
    school = await db.get(School, school_id)
    if school is None:
        raise NotFound(code="record.not_found")
    return school


@router.get("/{org_id}/{school_id}/cycles")
async def open_cycles(
    org_id: uuid.UUID, school_id: uuid.UUID, request: Request
) -> dict[str, object]:
    await ratelimit.hit(f"rl:apply_ip:{_ip(request)}", 120, 600)
    async with unit_of_work() as db:
        await _open_school(db, org_id, school_id)
        today = school_today()
        rows = (
            (
                await db.execute(
                    select(AdmissionCycle).where(
                        AdmissionCycle.school_id == school_id,
                        AdmissionCycle.status == "open",
                        AdmissionCycle.opens_on <= today,
                        AdmissionCycle.closes_on >= today,
                    )
                )
            )
            .scalars()
            .all()
        )
        out = []
        for c in rows:
            grades = (
                await db.execute(
                    select(SeatPlan.grade_level, SeatPlan.rte_seats).where(
                        SeatPlan.cycle_id == c.id
                    )
                )
            ).all()
            out.append(
                {
                    "id": str(c.id),
                    "name": c.name,
                    "closes_on": c.closes_on.isoformat(),
                    "grades": [{"grade_level": g, "rte": r > 0} for g, r in grades],
                    "required_documents": c.required_documents,
                }
            )
    return {"items": out}


@router.post("/{org_id}/{school_id}/otp")
async def request_code(
    org_id: uuid.UUID, school_id: uuid.UUID, body: OtpIn, request: Request
) -> dict[str, str]:
    phone = normalise_phone(body.phone)
    await ratelimit.hit(f"rl:apply_ip:{_ip(request)}", 20, 600)
    await ratelimit.hit(f"rl:apply_phone:{phone}", 5, 3600)
    async with unit_of_work() as db:
        await _open_school(db, org_id, school_id)
        cid = await create_challenge(
            db, PURPOSE, phone, {"org_id": str(org_id), "school_id": str(school_id)}
        )
    return {"challenge_id": str(cid)}


@router.post("/{org_id}/{school_id}/applications", status_code=201)
async def submit(
    org_id: uuid.UUID, school_id: uuid.UUID, body: PublicApplicationIn, request: Request
) -> dict[str, Any]:
    await ratelimit.hit(f"rl:apply_ip:{_ip(request)}", 20, 600)
    with tenant_scope(TenantContext(org_id=org_id)):
        return await _submit(org_id, school_id, body, request)


async def _submit(
    org_id: uuid.UUID, school_id: uuid.UUID, body: PublicApplicationIn, request: Request
) -> dict[str, Any]:
    async with unit_of_work() as db:
        payload = await verify_challenge(db, body.challenge_id, body.code, PURPOSE)
        if payload.get("org_id") != str(org_id) or payload.get("school_id") != str(school_id):
            raise ValidationFailed("The code is wrong or has expired", code="auth.code_invalid")
        await _open_school(db, org_id, school_id)
        cycle = await service.get_cycle(db, body.cycle_id)
        if cycle.school_id != school_id or not (
            cycle.opens_on <= school_today() <= cycle.closes_on
        ):
            raise NotFound(code="record.not_found")
        registry: ModuleRegistry = request.app.state.registry
        s: AdmissionsSettings = await settings_store.read(
            db, registry, org_id, school_id, "admissions"
        )
        verified = (
            await db.execute(
                select(OtpChallenge.destination).where(OtpChallenge.id == body.challenge_id)
            )
        ).scalar_one()
        first = next((g.phone for g in body.guardians if g.phone), None)
        if first is None or normalise_phone(first) != verified:
            raise ValidationFailed(
                "The first guardian's phone must be the one that got the code",
                code="admissions.phone_mismatch",
            )
        app = await service.create_application(db, cycle, body, s, "public", None)
        out = {"application_number": app.application_number, "status": app.status}
    return out
