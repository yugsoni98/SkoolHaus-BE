"""/api/v1/people: students, enrolments, guardians, staff and documents."""

import uuid
from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound, ValidationFailed
from app.core.http.pagination import page_from_rows, paginate
from app.core.http.sensitive import redact
from app.modules.academic.models import AcademicYear, Section
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.audit.writer import audit
from app.modules.identity.models import Person
from app.modules.people import students, visibility
from app.modules.people.models import Enrolment, Student
from app.modules.people.schemas import (
    ElectivesIn,
    EnrolmentCreate,
    EnrolmentPatch,
    IdentityIn,
    RollNumbersIn,
    StudentIn,
    StudentOut,
    StudentPatch,
)
from app.modules.people.settings import PeopleSettings
from app.modules.platform import settings_store

router = APIRouter()

S_R, S_W = "people.student.read", "people.student.manage"


async def people_settings(
    request: Request, db: TenantDB, actor: Actor, school_id: uuid.UUID
) -> PeopleSettings:
    s: PeopleSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, school_id, "people"
    )
    return s


async def _detail(db: TenantDB, actor: Actor, student: Student) -> dict[str, Any]:
    person = await db.get(Person, student.person_id)
    assert person is not None
    values = students.student_values(student, person)
    current = await students.current_enrolment(db, student.id)
    values["enrolment"] = students.enrolment_out(current) if current else None
    out = StudentOut.model_validate(values)
    reads: list[str] = []

    async def can(code: str) -> bool:
        return await visibility.reaches(db, actor, code, student)

    allowed = {
        c: await can(c)
        for c in (
            "people.student.read_health",
            "people.student.read_social",
            "people.student.read_identity",
        )
    }
    data = redact(out, lambda c: allowed.get(c, False), lambda name, meta: reads.append(meta.tag))
    if reads:
        await audit(
            db,
            "people.student.sensitive_read",
            target_type="student",
            target_id=student.id,
            changes={"tags": sorted(set(reads))},
            sensitive=frozenset(reads),
        )
    return data


@router.get("/students", dependencies=[require(S_R)])
async def list_students(
    actor: CurrentActor,
    db: TenantDB,
    school_id: uuid.UUID | None = None,
    year_id: uuid.UUID | None = None,
    class_id: uuid.UUID | None = None,
    section_id: uuid.UUID | None = None,
    status: str | None = None,
    q: str | None = Query(default=None, max_length=100),
    rte: bool | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, object]:
    stmt = (
        select(Student, Person, Enrolment)
        .join(Person, Person.id == Student.person_id)
        .outerjoin(Enrolment, Enrolment.student_id == Student.id)
        .outerjoin(AcademicYear, AcademicYear.id == Enrolment.year_id)
        .where(visibility.condition(actor, S_R))
    )
    if year_id:
        stmt = stmt.where(Enrolment.year_id == year_id)
    else:
        stmt = stmt.where((AcademicYear.status == "active") | (Enrolment.id.is_(None)))
    if school_id:
        stmt = stmt.where(Student.school_id == school_id)
    if class_id:
        stmt = stmt.where(Enrolment.class_id == class_id)
    if section_id:
        stmt = stmt.where(Enrolment.section_id == section_id)
    if status:
        stmt = stmt.where(Student.status == status)
    if rte is not None:
        stmt = stmt.where(Enrolment.rte.is_(rte))
    if q:
        term = q.strip().lower()
        if any(ch.isdigit() for ch in term):  # numbers match exactly, never fuzzily
            stmt = stmt.where(Student.search_text.contains(term, autoescape=True))
        else:
            stmt = stmt.where(
                Student.search_text.contains(term, autoescape=True)
                | Student.search_text.op("%>")(term)
            )
    rows: list[Any] = list((await db.execute(paginate(stmt, Student.id, cursor, limit))).all())  # type: ignore[arg-type]
    rows, nxt = page_from_rows(rows, limit, lambda r: r[0].id)
    items = [
        {
            "id": str(s.id),
            "school_id": str(s.school_id),
            "name": students.full_name(p),
            "admission_number": s.admission_number,
            "status": s.status,
            "gender": p.gender,
            "birth_date": p.birth_date.isoformat() if p.birth_date else None,
            "section_id": str(e.section_id) if e else None,
            "roll_number": e.roll_number if e else None,
            "rte": e.rte if e else None,
        }
        for s, p, e in rows
    ]
    return {"items": items, "next_cursor": nxt}


@router.post("/students", status_code=201, dependencies=[require(S_W)])
async def add_student(
    body: StudentIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    await visibility.require_school(actor, S_W, body.school_id)
    settings = await people_settings(request, db, actor, body.school_id)
    student, _ = await students.create(db, body, settings, actor.account_id)
    return await _detail(db, actor, student)


@router.get("/students/{student_id}", dependencies=[require(S_R)])
async def get_student(student_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    return await _detail(db, actor, await visibility.get_visible(db, actor, S_R, student_id))


@router.patch("/students/{student_id}", dependencies=[require(S_W)])
async def change_student(
    student_id: uuid.UUID, body: StudentPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, S_W, student_id)
    await visibility.require_school(actor, S_W, student.school_id)
    return await _detail(db, actor, await students.update(db, student, body, actor.account_id))


@router.post("/students/{student_id}/identity", dependencies=[require(S_W)])
async def set_identity(
    student_id: uuid.UUID, body: IdentityIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, S_W, student_id)
    await visibility.require_school(actor, S_W, student.school_id)
    await students.set_identity(
        db, student, body.aadhaar, body.clear_aadhaar, body.name_as_aadhaar, body.pen, body.apaar_id
    )
    return await _detail(db, actor, student)


@router.get(
    "/students/{student_id}/identity/aadhaar",
    dependencies=[require("people.student.read_identity")],
)
async def read_aadhaar(
    student_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    reason: str = Query(min_length=10, max_length=300),
) -> dict[str, Any]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, "people.student.read_identity", student_id)
    return {"aadhaar": await students.read_aadhaar(db, student, reason)}


# Enrolments ---------------------------------------------------------------------------


async def _enrolment(db: TenantDB, actor: Actor, enrolment_id: uuid.UUID, code: str) -> Enrolment:
    row = await db.get(Enrolment, enrolment_id)
    if row is None:
        raise NotFound(code="record.not_found")
    await visibility.get_visible(db, actor, code, row.student_id)
    if not code.endswith(".read"):
        await visibility.require_school(actor, code, row.school_id)
    return row


@router.get("/enrolments", dependencies=[require(S_R)])
async def list_enrolments(
    section_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    section = await db.get(Section, section_id)
    if section is None or not actor.scope_for(S_R).covers_section(section.school_id, section.id):
        raise NotFound(code="record.not_found")
    rows = (
        await db.execute(
            select(Enrolment, Student, Person)
            .join(Student, Student.id == Enrolment.student_id)
            .join(Person, Person.id == Student.person_id)
            .where(Enrolment.section_id == section_id)
            .order_by(Enrolment.roll_number.nulls_last(), Person.first_name)
        )
    ).all()
    return {
        "items": [
            {
                **students.enrolment_out(e),
                "student_id": str(s.id),
                "name": students.full_name(p),
                "admission_number": s.admission_number,
            }
            for e, s, p in rows
        ]
    }


@router.post("/enrolments", status_code=201, dependencies=[require(S_W)])
async def add_enrolment(body: EnrolmentCreate, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, S_W, body.student_id)
    await visibility.require_school(actor, S_W, student.school_id)
    earlier = await students.current_enrolment(db, student.id)
    row = await students.enrol(db, student, body, actor.account_id, new_to_school=earlier is None)
    return students.enrolment_out(row)


@router.patch("/enrolments/{enrolment_id}", dependencies=[require(S_W)])
async def change_enrolment(
    enrolment_id: uuid.UUID, body: EnrolmentPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await _enrolment(db, actor, enrolment_id, S_W)
    return students.enrolment_out(await students.change_enrolment(db, row, body, actor.account_id))


@router.put("/enrolments/{enrolment_id}/electives", dependencies=[require(S_W)])
async def set_electives(
    enrolment_id: uuid.UUID, body: ElectivesIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await _enrolment(db, actor, enrolment_id, S_W)
    await students.set_electives(db, row, body.class_subject_ids)
    return {
        "enrolment_id": str(row.id),
        "class_subject_ids": [str(i) for i in dict.fromkeys(body.class_subject_ids)],
    }


@router.post("/sections/{section_id}/roll-numbers", dependencies=[require(S_W)])
async def roll_numbers(
    section_id: uuid.UUID, body: RollNumbersIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    section = await db.get(Section, section_id)
    if section is None:
        raise NotFound(code="record.not_found")
    await visibility.require_school(actor, S_W, section.school_id)
    order = (
        body.order
        or (await people_settings(request, db, actor, section.school_id)).roll_number_order
    )
    if order not in students.ORDERS:
        raise ValidationFailed("Unknown order", code="people.roll_order")
    return {"numbered": await students.number_section(db, section, order), "order": order}
