"""/api/v1/admissions: cycles, seat plans, enquiries and applications."""

import uuid
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from app.core.http.deps import TenantDB
from app.core.http.errors import Forbidden, NotFound, ValidationFailed
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.admissions import draw, enrol, service
from app.modules.admissions.models import AdmissionCycle, Application, Enquiry, SeatDraw
from app.modules.admissions.schemas import (
    ApplicationIn,
    AssessmentIn,
    CycleIn,
    CyclePatch,
    DrawIn,
    EnquiryIn,
    EnquiryPatch,
    EnrolIn,
    SeatsIn,
    StatusIn,
)
from app.modules.audit.writer import audit
from app.modules.identity.normalise import normalise_phone
from app.modules.people.router import SUBJECT_CHECKS
from app.modules.people.settings import AdmissionsSettings, PeopleSettings
from app.modules.platform import settings_store

router = APIRouter()

R, W, DECIDE = "admissions.application.read", "admissions.application.manage", "admissions.decide"
DECISIONS = ("offered", "rejected", "waitlisted")


async def admissions_settings(
    request: Request, db: TenantDB, actor: Actor, school_id: uuid.UUID
) -> AdmissionsSettings:
    s: AdmissionsSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, school_id, "admissions"
    )
    return s


def _school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    if not actor.scope_for(code).covers_school(school_id):
        raise NotFound(code="record.not_found")


async def _cycle(db: TenantDB, actor: Actor, cycle_id: uuid.UUID, code: str) -> AdmissionCycle:
    cycle = await service.get_cycle(db, cycle_id)
    _school(actor, code, cycle.school_id)
    return cycle


async def _application(db: TenantDB, actor: Actor, app_id: uuid.UUID, code: str) -> Application:
    app = await service.get_application(db, app_id)
    _school(actor, code, app.school_id)
    return app


@router.get("/cycles", dependencies=[require(R)])
async def list_cycles(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    _school(actor, R, school_id)
    rows = (
        await db.execute(
            select(AdmissionCycle)
            .where(AdmissionCycle.school_id == school_id)
            .order_by(AdmissionCycle.opens_on.desc())
        )
    ).scalars()
    return {"items": [service.cycle_out(c) for c in rows]}


@router.post("/cycles", status_code=201, dependencies=[require(DECIDE)])
async def add_cycle(body: CycleIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    row = await service.create_cycle(db, body, actor.account_id)
    _school(actor, DECIDE, row.school_id)
    return service.cycle_out(row)


@router.patch("/cycles/{cycle_id}", dependencies=[require(DECIDE)])
async def change_cycle(
    cycle_id: uuid.UUID, body: CyclePatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    cycle = await _cycle(db, actor, cycle_id, DECIDE)
    return service.cycle_out(
        await service.change_cycle(db, cycle, body.model_dump(exclude_unset=True))
    )


@router.get("/cycles/{cycle_id}/seats", dependencies=[require(R)])
async def get_seats(cycle_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    cycle = await _cycle(db, actor, cycle_id, R)
    return {"items": await service.seats(db, cycle.id)}


@router.put("/cycles/{cycle_id}/seats", dependencies=[require(DECIDE)])
async def put_seats(
    cycle_id: uuid.UUID, body: SeatsIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    cycle = await _cycle(db, actor, cycle_id, DECIDE)
    s = await admissions_settings(request, db, actor, cycle.school_id)
    await service.set_seats(db, cycle, body.seats, s, actor.account_id)
    return {"items": await service.seats(db, cycle.id)}


@router.get("/cycles/{cycle_id}/funnel", dependencies=[require(R)])
async def funnel(cycle_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    cycle = await _cycle(db, actor, cycle_id, R)
    by_status = dict(
        (
            await db.execute(
                select(Application.status, func.count())
                .where(Application.cycle_id == cycle.id)
                .group_by(Application.status)
            )
        ).all()
    )
    enquiries = dict(
        (
            await db.execute(
                select(Enquiry.source, func.count())
                .where(Enquiry.cycle_id == cycle.id)
                .group_by(Enquiry.source)
            )
        ).all()
    )
    converted = (
        await db.execute(
            select(func.count())
            .select_from(Enquiry)
            .where(Enquiry.cycle_id == cycle.id, Enquiry.status == "converted")
        )
    ).scalar_one()
    return {
        "applications": by_status,
        "enquiries_by_source": enquiries,
        "enquiries": sum(enquiries.values()),
        "converted": converted,
    }


# Enquiries ----------------------------------------------------------------------------


@router.get("/enquiries", dependencies=[require(R)])
async def list_enquiries(
    cycle_id: uuid.UUID, actor: CurrentActor, db: TenantDB, status: str | None = None
) -> dict[str, object]:
    cycle = await _cycle(db, actor, cycle_id, R)
    stmt = select(Enquiry).where(Enquiry.cycle_id == cycle.id)
    if status:
        stmt = stmt.where(Enquiry.status == status)
    rows = (
        await db.execute(stmt.order_by(Enquiry.follow_up_on.nulls_last(), Enquiry.created_at))
    ).scalars()
    return {"items": [service.enquiry_out(e) for e in rows]}


@router.post("/enquiries", status_code=201, dependencies=[require(W)])
async def add_enquiry(body: EnquiryIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    cycle = await _cycle(db, actor, body.cycle_id, W)
    row = Enquiry(
        org_id=cycle.org_id,
        school_id=cycle.school_id,
        cycle_id=cycle.id,
        child_name=body.child_name,
        birth_date=body.birth_date,
        grade_level=body.grade_level,
        guardian_name=body.guardian_name,
        phone=normalise_phone(body.phone),
        email=body.email,
        source=body.source,
        follow_up_on=body.follow_up_on,
        note=body.note,
        assigned_to=actor.account_id,
        created_by=actor.account_id,
    )
    db.add(row)
    await db.flush()
    await audit(db, "admissions.enquiry.created", target_type="enquiry", target_id=row.id)
    return service.enquiry_out(row)


@router.patch("/enquiries/{enquiry_id}", dependencies=[require(W)])
async def change_enquiry(
    enquiry_id: uuid.UUID, body: EnquiryPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await db.get(Enquiry, enquiry_id)
    if row is None:
        raise NotFound(code="record.not_found")
    _school(actor, W, row.school_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    await db.flush()
    return service.enquiry_out(row)


# Applications -------------------------------------------------------------------------


@router.get("/applications", dependencies=[require(R)])
async def list_applications(
    cycle_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    status: str | None = None,
    grade_level: str | None = None,
    pool: str | None = None,
) -> dict[str, object]:
    cycle = await _cycle(db, actor, cycle_id, R)
    stmt = select(Application).where(Application.cycle_id == cycle.id)
    if status:
        stmt = stmt.where(Application.status == status)
    if grade_level:
        stmt = stmt.where(Application.grade_level == grade_level)
    if pool:
        stmt = stmt.where(Application.pool == pool)
    rows = (await db.execute(stmt.order_by(Application.application_number))).scalars()
    return {"items": [service.application_out(a) for a in rows]}


@router.post("/applications", status_code=201, dependencies=[require(W)])
async def add_application(
    body: ApplicationIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    cycle = await _cycle(db, actor, body.cycle_id, W)
    s = await admissions_settings(request, db, actor, cycle.school_id)
    row = await service.create_application(db, cycle, body, s, "staff", actor.account_id)
    return service.application_out(row)


@router.get("/applications/{application_id}", dependencies=[require(R)])
async def get_application(
    application_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    app = await _application(db, actor, application_id, R)
    return {**service.application_out(app), "history": await service.history(db, app.id)}


@router.post("/applications/{application_id}/status", dependencies=[require(W)])
async def move_application(
    application_id: uuid.UUID, body: StatusIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    app = await _application(db, actor, application_id, W)
    if body.to in DECISIONS:
        if not actor.has(DECIDE):
            raise Forbidden(details={"missing": [DECIDE]})
        _school(actor, DECIDE, app.school_id)
    s = await admissions_settings(request, db, actor, app.school_id)
    app = await service.move(db, app, body.to, body.note, s, actor.account_id)
    return {**service.application_out(app), "history": await service.history(db, app.id)}


@router.post("/applications/{application_id}/assessment", dependencies=[require(DECIDE)])
async def assess(
    application_id: uuid.UUID,
    body: AssessmentIn,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
) -> dict[str, Any]:
    not_during_support(actor)
    app = await _application(db, actor, application_id, DECIDE)
    s = await admissions_settings(request, db, actor, app.school_id)
    if not service.screening_allowed(app.grade_level, s):
        raise ValidationFailed(
            "Tests and interviews aren't allowed for this class: RTE section 13 bars "
            "screening children or parents at admission.",
            code="admissions.screening_not_allowed",
        )
    app.assessment = body.model_dump()
    await db.flush()
    await audit(
        db,
        "admissions.application.assessed",
        target_type="application",
        target_id=app.id,
        changes={"score": body.score},
    )
    return service.application_out(app)


# Draw and enrolment -------------------------------------------------------------------


@router.post("/cycles/{cycle_id}/draw", status_code=201, dependencies=[require(DECIDE)])
async def run_draw(
    cycle_id: uuid.UUID, body: DrawIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    cycle = await _cycle(db, actor, cycle_id, DECIDE)
    s = await admissions_settings(request, db, actor, cycle.school_id)
    row = await draw.run(db, cycle, body.grade_level, body.pool, body.seed, s, actor.account_id)
    return draw.draw_out(row)


@router.get("/cycles/{cycle_id}/draws", dependencies=[require(R)])
async def list_draws(cycle_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    cycle = await _cycle(db, actor, cycle_id, R)
    rows = (await db.execute(select(SeatDraw).where(SeatDraw.cycle_id == cycle.id))).scalars()
    return {"items": [draw.draw_out(r) for r in rows]}


@router.get("/draws/{draw_id}/verify", dependencies=[require(R)])
async def verify_draw(draw_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    row = await db.get(SeatDraw, draw_id)
    if row is None:
        raise NotFound(code="record.not_found")
    _school(actor, R, row.school_id)
    return await draw.verify(db, row.id)


@router.post("/applications/{application_id}/enrol", dependencies=[require(W)])
async def enrol_application(
    application_id: uuid.UUID, body: EnrolIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    app = await _application(db, actor, application_id, W)
    if not actor.scope_for("people.student.manage").covers_school(app.school_id):
        raise Forbidden(details={"missing": ["people.student.manage"]})
    settings: PeopleSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, app.school_id, "people"
    )
    student = await enrol.enrol(
        db,
        app,
        body.section_id,
        body.admission_date,
        settings,
        body.exception_reason,
        body.board_reference,
        actor.account_id,
        link_student_id=body.link_student_id,
        create_anyway_reason=body.create_anyway_reason,
    )
    return {
        "application": service.application_out(app),
        "student_id": str(student.id),
        "admission_number": student.admission_number,
    }


async def _application_subject(
    db: TenantDB, actor: Actor, subject_id: uuid.UUID, code: str
) -> uuid.UUID:
    app = await service.get_application(db, subject_id)
    _school(actor, code, app.school_id)
    return app.school_id


SUBJECT_CHECKS["application"] = _application_subject
