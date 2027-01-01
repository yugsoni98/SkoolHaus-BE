"""/api/v1/people: students, enrolments, guardians, staff and documents."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core import sheets
from app.core.config import get_settings
from app.core.files import storage
from app.core.http.deps import TenantDB
from app.core.http.errors import Forbidden, NotFound, ValidationFailed
from app.core.http.pagination import page_from_rows, paginate
from app.core.http.sensitive import redact
from app.core.jobs import files as job_files
from app.modules.academic.models import AcademicYear, PromotionMap, Section
from app.modules.access import job_actor
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.access.service import check_owner_target
from app.modules.audit.writer import audit, audit_download
from app.modules.identity.models import Person, UserAccount
from app.modules.people import (
    documents,
    gov_ids,
    guardians,
    leaving,
    matching,
    privacy,
    sheet_export,
    staff,
    students,
    visibility,
)
from app.modules.people import jobs as people_jobs
from app.modules.people.models import (
    DataRequest,
    Enrolment,
    Guardian,
    GuardianMatchFlag,
    StaffProfile,
    Student,
    StudentGuardian,
    TransferCertificate,
)
from app.modules.people.schemas import (
    CheckIn,
    ConsentIn,
    DocumentDecision,
    ElectivesIn,
    EnrolmentCreate,
    EnrolmentPatch,
    GuardianIn,
    GuardianPatch,
    IdentityIn,
    LeaveIn,
    LinkIn,
    LinkPatch,
    MatchIn,
    PromoteIn,
    ReadmitIn,
    RollNumbersIn,
    StaffIn,
    StaffPatch,
    StudentIn,
    StudentLeaveIn,
    StudentOut,
    StudentPatch,
    TcCancelIn,
    TcIn,
)
from app.modules.people.settings import PeopleSettings
from app.modules.platform import settings_store

router = APIRouter()


def _file(data: bytes, name: str, media: str) -> Response:
    return Response(
        data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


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

    async def can(code: str) -> bool:
        return await visibility.reaches(db, actor, code, student)

    allowed = {
        c: await can(c)
        for c in (
            "people.student.read_health",
            "people.student.read_social",
            "people.student.read_identity",
            "people.student.read_ids",
        )
    }
    # PEN and APAAR ID are decrypted only for a reader who may see them.
    values = students.student_values(student, person, ids=allowed["people.student.read_ids"])
    current = await students.current_enrolment(db, student.id)
    values["enrolment"] = students.enrolment_out(current) if current else None
    out = StudentOut.model_validate(values)
    reads: list[str] = []
    data = redact(out, lambda c: allowed.get(c, False), lambda name, meta: reads.append(meta.tag))
    reads = [t for t in reads if t != "gov_id"]  # shown by role, not a sensitive read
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
    limit: int = Query(50, ge=1, le=500),
) -> dict[str, object]:
    # Two steps, so the plan never depends on fresh table statistics: first the page of
    # student ids, driven by the student table alone, then their names and enrolments.
    stmt = select(Student.id).where(visibility.condition(actor, S_R))
    place = select(Enrolment.student_id)
    if year_id:
        place = place.where(Enrolment.year_id == year_id)
    if class_id:
        place = place.where(Enrolment.class_id == class_id)
    if section_id:
        place = place.where(Enrolment.section_id == section_id)
    if rte is not None:
        place = place.where(Enrolment.rte.is_(rte))
    if year_id or class_id or section_id or rte is not None:
        stmt = stmt.where(Student.id.in_(place))
    if school_id:
        stmt = stmt.where(Student.school_id == school_id)
    if status:
        stmt = stmt.where(Student.status == status)
    if q:
        term = q.strip().lower()
        if any(ch.isdigit() for ch in term):  # numbers match exactly, never fuzzily
            match = Student.search_text.contains(term, autoescape=True)
            digits = gov_ids.clean(term)
            if digits.isdigit() and 11 <= len(digits) <= 20:  # a whole PEN or APAAR ID
                match = match | gov_ids.pen_is(digits) | gov_ids.apaar_is(digits)
            stmt = stmt.where(match)
        else:
            stmt = stmt.where(
                Student.search_text.contains(term, autoescape=True)
                | Student.search_text.op("%>")(term)
            )
    ids = list((await db.execute(paginate(stmt, Student.id, cursor, limit))).scalars())
    ids, nxt = page_from_rows(ids, limit, lambda r: r)
    kids = {
        s.id: s for s in (await db.execute(select(Student).where(Student.id.in_(ids)))).scalars()
    }
    people = {
        p.id: p
        for p in (
            await db.execute(
                select(Person).where(Person.id.in_([k.person_id for k in kids.values()]))
            )
        ).scalars()
    }
    found = {sid: (k, people[k.person_id]) for sid, k in kids.items()}
    places: dict[uuid.UUID, Enrolment] = {}
    enrolments = select(Enrolment).where(Enrolment.student_id.in_(ids))
    if year_id:
        enrolments = enrolments.where(Enrolment.year_id == year_id)
    else:
        enrolments = enrolments.join(AcademicYear, AcademicYear.id == Enrolment.year_id).where(
            AcademicYear.status == "active"
        )
    for e in (await db.execute(enrolments)).scalars():
        places[e.student_id] = e
    items = []
    for sid in ids:
        s, p = found[sid]
        place_row = places.get(sid)
        items.append(
            {
                "id": str(s.id),
                "school_id": str(s.school_id),
                "name": students.full_name(p),
                "admission_number": s.admission_number,
                "status": s.status,
                "gender": p.gender,
                "birth_date": p.birth_date.isoformat() if p.birth_date else None,
                "section_id": str(place_row.section_id) if place_row else None,
                "roll_number": place_row.roll_number if place_row else None,
                "rte": place_row.rte if place_row else None,
            }
        )
    return {"items": items, "next_cursor": nxt}


@router.post("/students", status_code=201, dependencies=[require(S_W)])
async def add_student(
    body: StudentIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    await visibility.require_school(actor, S_W, body.school_id)
    settings = await people_settings(request, db, actor, body.school_id)
    check = body.existing_check
    matches = await matching.find_existing(
        db,
        body.school_id,
        body.first_name,
        body.last_name,
        body.birth_date,
        check.phones if check else [],
        check.aadhaar if check else None,
        check.pen if check else None,
        check.apaar_id if check else None,
    )
    matching.guard(matches, body.create_anyway_reason)
    student, _ = await students.create(db, body, settings, actor.account_id)
    await matching.record_override(db, student, matches, body.create_anyway_reason)
    return await _detail(db, actor, student)


@router.post("/students/matches", dependencies=[require(S_W)])
async def find_matches(body: MatchIn, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    """Pupils on record who look like a child about to be admitted."""
    not_during_support(actor)
    await visibility.require_school(actor, S_W, body.school_id)
    items = await matching.find_existing(
        db,
        body.school_id,
        body.first_name,
        body.last_name,
        body.birth_date,
        body.phones,
        body.aadhaar,
        body.pen,
        body.apaar_id,
    )
    return {"items": items}


@router.post("/students/{student_id}/readmit", dependencies=[require(S_W)])
async def readmit_student(
    student_id: uuid.UUID, body: ReadmitIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Admit a pupil who left again, on their own record, with a new place. carried_over
    says what was set up again for them, such as their fees."""
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, S_W, student_id)
    await visibility.require_school(actor, S_W, student.school_id)
    done = await matching.readmit(
        db,
        student,
        body.enrolment,
        body.reason,
        "staff",
        actor.account_id,
        request.app.state.registry,
    )
    return {**await _detail(db, actor, student), "carried_over": done.carried_over}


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


# Guardians ----------------------------------------------------------------------------

G_R, G_W = "people.guardian.read", "people.guardian.manage"


async def _guardian(db: TenantDB, actor: Actor, guardian_id: uuid.UUID, code: str) -> Guardian:
    row = await db.get(Guardian, guardian_id)
    if row is None:
        raise NotFound(code="record.not_found")
    if row.account_id == actor.account_id and actor.has(code):
        return row
    kids = (
        (
            await db.execute(
                select(Student)
                .join(StudentGuardian, StudentGuardian.student_id == Student.id)
                .where(StudentGuardian.guardian_id == row.id)
            )
        )
        .scalars()
        .all()
    )
    for kid in kids:
        if await visibility.reaches(db, actor, code, kid):
            return row
    if not kids and code == G_W and actor.has(G_W):
        return row  # a guardian not linked yet, just added by this school's staff
    raise NotFound(code="record.not_found")


async def _guardian_view(db: TenantDB, actor: Actor, g: Guardian) -> dict[str, Any]:
    person = await db.get(Person, g.person_id)
    assert person is not None
    kids = (
        (
            await db.execute(
                select(Student)
                .join(StudentGuardian, StudentGuardian.student_id == Student.id)
                .where(StudentGuardian.guardian_id == g.id)
            )
        )
        .scalars()
        .all()
    )
    social = any(
        [await visibility.reaches(db, actor, "people.student.read_social", k) for k in kids]
    )
    return guardians.guardian_out(g, person, social)


@router.get("/guardians", dependencies=[require(G_R)])
async def find_guardians(
    actor: CurrentActor, db: TenantDB, phone: str = Query(min_length=6, max_length=20)
) -> dict[str, object]:
    """Exact phone lookup to spot a guardian the trust already has (siblings). Staff who can
    manage guardians see the match with its children count; others only matches they reach."""
    items = []
    for g in await guardians.find_by_phone(db, phone):
        try:
            await _guardian(db, actor, g.id, G_R)
            items.append(await _guardian_view(db, actor, g))
        except NotFound:
            if actor.has(G_W):
                person = await db.get(Person, g.person_id)
                assert person is not None
                n = (
                    await db.execute(
                        select(StudentGuardian.id).where(StudentGuardian.guardian_id == g.id)
                    )
                ).all()
                items.append(
                    {
                        "id": str(g.id),
                        "first_name": person.first_name,
                        "last_name": person.last_name,
                        "children": len(n),
                        "elsewhere": True,
                    }
                )
    return {"items": items}


@router.post("/guardians", status_code=201, dependencies=[require(G_W)])
async def add_guardian(body: GuardianIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    g = await guardians.create(db, actor.org_id, body, actor.account_id)
    return await _guardian_view(db, actor, g)


@router.get("/guardians/{guardian_id}", dependencies=[require(G_R)])
async def get_guardian(guardian_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    return await _guardian_view(db, actor, await _guardian(db, actor, guardian_id, G_R))


@router.patch("/guardians/{guardian_id}", dependencies=[require(G_W)])
async def change_guardian(
    guardian_id: uuid.UUID, body: GuardianPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    g = await _guardian(db, actor, guardian_id, G_W)
    return await _guardian_view(db, actor, await guardians.change(db, g, body, actor.account_id))


@router.post("/guardians/{guardian_id}/invite", dependencies=[require(G_W)])
async def invite_guardian(
    guardian_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    g = await _guardian(db, actor, guardian_id, G_W)
    account = await guardians.invite(db, g, actor.account_id)
    return {"account_id": str(account.id), "status": account.status}


async def _student_links(db: TenantDB, actor: Actor, student: Student) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(StudentGuardian, Guardian, Person)
            .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
            .join(Person, Person.id == Guardian.person_id)
            .where(StudentGuardian.student_id == student.id)
            .order_by(StudentGuardian.is_primary.desc(), Person.first_name)
        )
    ).all()
    full = actor.scope_for(G_W).covers_school(student.school_id) and actor.has(G_W)
    social = await visibility.reaches(db, actor, "people.student.read_social", student)
    return [
        {**guardians.guardian_out(g, p, social), **guardians.link_out(sg, full)}
        for sg, g, p in rows
    ]


@router.get("/students/{student_id}/guardians", dependencies=[require(G_R)])
async def list_links(student_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    student = await visibility.get_visible(db, actor, G_R, student_id)
    return {"items": await _student_links(db, actor, student)}


@router.post("/students/{student_id}/guardians", status_code=201, dependencies=[require(G_W)])
async def add_link(
    student_id: uuid.UUID, body: LinkIn, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, G_W, student_id)
    await visibility.require_school(actor, G_W, student.school_id)
    if (body.guardian_id is None) == (body.guardian is None):
        raise ValidationFailed(
            "Give an existing guardian or a new one", code="people.guardian_shape"
        )
    if body.guardian_id:
        g = await db.get(Guardian, body.guardian_id)
        if g is None:
            raise NotFound(code="record.not_found")
    else:
        assert body.guardian is not None
        g = await guardians.create(db, actor.org_id, body.guardian, actor.account_id)
    await guardians.link(db, student, g, body, actor.account_id)
    return {"items": await _student_links(db, actor, student)}


@router.patch("/students/{student_id}/guardians/{guardian_id}", dependencies=[require(G_W)])
async def change_link(
    student_id: uuid.UUID,
    guardian_id: uuid.UUID,
    body: LinkPatch,
    actor: CurrentActor,
    db: TenantDB,
) -> dict[str, object]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, G_W, student_id)
    await visibility.require_school(actor, G_W, student.school_id)
    row = await guardians.get_link(db, student.id, guardian_id)
    await guardians.change_link(db, row, body, actor.account_id)
    return {"items": await _student_links(db, actor, student)}


@router.delete("/students/{student_id}/guardians/{guardian_id}", dependencies=[require(G_W)])
async def remove_link(
    student_id: uuid.UUID, guardian_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, G_W, student_id)
    await visibility.require_school(actor, G_W, student.school_id)
    await guardians.unlink(db, await guardians.get_link(db, student.id, guardian_id))
    return {"items": await _student_links(db, actor, student)}


# Possible same family --------------------------------------------------------------


class FlagResolveIn(BaseModel):
    action: Literal["separate", "merge"]


async def _flag_guardian(db: TenantDB, guardian_id: uuid.UUID) -> dict[str, Any]:
    g = await db.get(Guardian, guardian_id)
    if g is None:
        return {"id": str(guardian_id), "name": None, "phones": [], "children": 0}
    p = await db.get(Person, g.person_id)
    n = (
        await db.execute(select(StudentGuardian.id).where(StudentGuardian.guardian_id == g.id))
    ).all()
    return {
        "id": str(g.id),
        "name": " ".join(x for x in (p.first_name, p.last_name) if x) if p else None,
        "phones": g.phones,
        "children": len(n),
        "signs_in": g.account_id is not None,
    }


async def _flag_out(db: TenantDB, f: GuardianMatchFlag) -> dict[str, Any]:
    student = await db.get(Student, f.student_id)
    person = await db.get(Person, student.person_id) if student else None
    return {
        "id": str(f.id),
        "status": f.status,
        "reason": f.reason,
        "source": f.source,
        "created_at": f.created_at.isoformat(),
        "resolved_at": f.resolved_at.isoformat() if f.resolved_at else None,
        "student": {
            "id": str(f.student_id),
            "name": students.full_name(person) if person else None,
            "admission_number": student.admission_number if student else None,
        },
        "guardian": await _flag_guardian(db, f.guardian_id),
        "other": await _flag_guardian(db, f.other_guardian_id),
    }


@router.get("/guardian-flags", dependencies=[require(G_R)])
async def list_guardian_flags(
    actor: CurrentActor,
    db: TenantDB,
    school_id: uuid.UUID,
    status: Literal["open", "separate", "merged"] | None = "open",
) -> dict[str, Any]:
    """Guardians an import or admission made beside one with the same phone, for staff to
    confirm as different people or merge."""
    await visibility.require_school(actor, G_R, school_id)
    stmt = select(GuardianMatchFlag).where(GuardianMatchFlag.school_id == school_id)
    if status:
        stmt = stmt.where(GuardianMatchFlag.status == status)
    rows = (
        await db.execute(stmt.order_by(GuardianMatchFlag.created_at.desc()).limit(500))
    ).scalars()
    return {"items": [await _flag_out(db, f) for f in rows]}


@router.post("/guardian-flags/{flag_id}/resolve", dependencies=[require(G_W)])
async def resolve_guardian_flag(
    flag_id: uuid.UUID, body: FlagResolveIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    f = await db.get(GuardianMatchFlag, flag_id)
    if f is None or not actor.scope_for(G_W).covers_school(f.school_id):
        raise NotFound(code="record.not_found")
    return await _flag_out(db, await guardians.resolve_flag(db, f, body.action, actor.account_id))


@router.get("/students/{student_id}/siblings", dependencies=[require(S_R)])
async def siblings(student_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    """Children who share a guardian, across the trust's schools. Siblings the caller can't
    see show only as a count."""
    student = await visibility.get_visible(db, actor, S_R, student_id)
    shared = select(StudentGuardian.guardian_id).where(StudentGuardian.student_id == student.id)
    rows = (
        await db.execute(
            select(Student, Person)
            .join(Person, Person.id == Student.person_id)
            .join(StudentGuardian, StudentGuardian.student_id == Student.id)
            .where(StudentGuardian.guardian_id.in_(shared), Student.id != student.id)
            .distinct()
        )
    ).all()
    items, hidden = [], 0
    for s, p in rows:
        if await visibility.reaches(db, actor, S_R, s):
            items.append(
                {
                    "id": str(s.id),
                    "school_id": str(s.school_id),
                    "name": students.full_name(p),
                    "admission_number": s.admission_number,
                    "status": s.status,
                }
            )
        else:
            hidden += 1
    return {"items": items, "others": hidden}


# Documents and consents ---------------------------------------------------------------

D_R, D_W = "people.document.read", "people.document.verify"
SubjectCheck = Callable[[TenantDB, Actor, uuid.UUID, str], Awaitable[uuid.UUID]]
SUBJECT_CHECKS: dict[str, SubjectCheck] = {}


async def _student_subject(
    db: TenantDB, actor: Actor, subject_id: uuid.UUID, code: str
) -> uuid.UUID:
    student = await visibility.get_visible(db, actor, code, subject_id)
    if code == D_W:
        await visibility.require_school(actor, code, student.school_id)
    return student.school_id


async def _guardian_subject(
    db: TenantDB, actor: Actor, subject_id: uuid.UUID, code: str
) -> uuid.UUID:
    g = await _guardian(db, actor, subject_id, code)
    school = (
        await db.execute(
            select(StudentGuardian.school_id).where(StudentGuardian.guardian_id == g.id).limit(1)
        )
    ).scalar_one_or_none()
    if school is None:
        raise NotFound(code="record.not_found")
    return school


SUBJECT_CHECKS["student"] = _student_subject
SUBJECT_CHECKS["guardian"] = _guardian_subject


async def _read_body(request: Request) -> bytes:
    limit = get_settings().files_max_bytes
    declared = int(request.headers.get("content-length") or 0)
    if declared > limit:
        raise ValidationFailed(
            f"Files can be up to {limit // (1024 * 1024)} MB", code="file.too_large"
        )
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise ValidationFailed(
                f"Files can be up to {limit // (1024 * 1024)} MB", code="file.too_large"
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/{subject_type}s/{subject_id}/documents", status_code=201, dependencies=[require(D_W)]
)
async def upload_document(
    subject_type: Literal["student", "guardian", "application"],
    subject_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    kind: str = Query(max_length=24),
    name: str | None = Query(default=None, max_length=200),
) -> dict[str, Any]:
    """The file is the raw request body (PDF, JPEG, PNG or WebP, checked by its bytes)."""
    not_during_support(actor)
    school_id = await SUBJECT_CHECKS[subject_type](db, actor, subject_id, D_W)
    data = await _read_body(request)
    row = await documents.upload(
        db, actor.org_id, school_id, subject_type, subject_id, kind, data, name, actor.account_id
    )
    return documents.document_out(row)


@router.get("/students/{student_id}/documents", dependencies=[require(D_R)])
async def student_documents(
    student_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    student = await visibility.get_visible(db, actor, D_R, student_id)
    docs = await documents.for_subject(db, "student", student.id)
    return {
        "items": [documents.document_out(d) for d in docs],
        "checklist": await documents.student_checklist(db, student),
    }


@router.get("/applications/{application_id}/documents", dependencies=[require(D_R)])
async def application_documents(
    application_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    await SUBJECT_CHECKS["application"](db, actor, application_id, D_R)
    docs = await documents.for_subject(db, "application", application_id)
    return {"items": [documents.document_out(d) for d in docs]}


@router.get("/guardians/{guardian_id}/documents", dependencies=[require(D_R)])
async def guardian_documents(
    guardian_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    await _guardian_subject(db, actor, guardian_id, D_R)
    docs = await documents.for_subject(db, "guardian", guardian_id)
    return {"items": [documents.document_out(d) for d in docs]}


@router.patch("/documents/{document_id}", dependencies=[require(D_W)])
async def decide_document(
    document_id: uuid.UUID, body: DocumentDecision, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await documents.get(db, document_id)
    await SUBJECT_CHECKS[row.subject_type](db, actor, row.subject_id, D_W)
    return documents.document_out(
        await documents.decide(db, row, body.status, body.note, actor.account_id)
    )


@router.get("/documents/{document_id}/link", dependencies=[require(D_R)])
async def document_link(
    document_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    row = await documents.get(db, document_id)
    await SUBJECT_CHECKS[row.subject_type](db, actor, row.subject_id, D_R)
    token = storage.link_token(actor.org_id, row.file_id, actor.account_id)
    await audit(
        db,
        "people.document.link",
        target_type=row.subject_type,
        target_id=row.subject_id,
        changes={"document_id": str(row.id)},
    )
    return {
        "url": f"/api/v1/files/download?t={token}",
        "expires_in": get_settings().file_link_seconds,
    }


async def _consent_access(db: TenantDB, actor: Actor, student_id: uuid.UUID) -> Student:
    """Staff who manage guardians record consents; a linked guardian records their own."""
    student = await visibility.get_visible(db, actor, S_R, student_id)
    if actor.scope_for(G_W).covers_school(student.school_id) and actor.has(G_W):
        return student
    linked = (
        await db.execute(
            guardians.child_ids_stmt(actor.account_id).where(
                StudentGuardian.student_id == student.id
            )
        )
    ).first()
    if linked is None:
        raise Forbidden(
            "Only the school or the child's guardian can record this",
            code="people.consent_forbidden",
        )
    return student


@router.get("/students/{student_id}/consents", dependencies=[require(S_R)])
async def get_consents(student_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    student = await visibility.get_visible(db, actor, S_R, student_id)
    return await documents.consents(db, student.id)


@router.post("/students/{student_id}/consents", status_code=201, dependencies=[require(S_R)])
async def add_consent(
    student_id: uuid.UUID, body: ConsentIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    student = await _consent_access(db, actor, student_id)
    guardian_id = body.guardian_id
    if guardian_id is None:
        mine = (
            await db.execute(select(Guardian.id).where(Guardian.account_id == actor.account_id))
        ).scalar_one_or_none()
        guardian_id = mine
    if guardian_id is not None:
        await guardians.get_link(db, student.id, guardian_id)
    await documents.record_consent(
        db,
        student,
        guardian_id,
        body.purpose,
        body.given,
        body.method,
        body.note,
        actor.account_id,
        proof_document_id=body.proof_document_id,
        paper_kept_at=body.paper_kept_at,
    )
    return await documents.consents(db, student.id)


@router.post("/students/{student_id}/consents/proof", status_code=201, dependencies=[require(G_W)])
async def upload_consent_proof(
    student_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    name: str | None = Query(default=None, max_length=200),
) -> dict[str, Any]:
    """A scan or photo of a signed paper consent form (the raw request body: PDF, JPEG, PNG
    or WebP). Pass the returned id as proof_document_id when recording the consent."""
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, S_R, student_id)
    await visibility.require_school(actor, G_W, student.school_id)
    data = await _read_body(request)
    row = await documents.upload(
        db,
        actor.org_id,
        student.school_id,
        "student",
        student.id,
        "consent_form",
        data,
        name,
        actor.account_id,
    )
    return documents.document_out(row)


@router.get("/consents/proof/{document_id}/link", dependencies=[require(G_R)])
async def consent_proof_link(
    document_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """A short-lived link to a consent form's scan, for staff who see the consent overview."""
    row = await documents.get(db, document_id)
    if row.kind != "consent_form" or row.subject_type != "student":
        raise NotFound(code="record.not_found")
    student = await visibility.get_visible(db, actor, S_R, row.subject_id)
    await visibility.require_school(actor, G_R, student.school_id)
    token = storage.link_token(actor.org_id, row.file_id, actor.account_id)
    await audit(
        db,
        "people.document.link",
        target_type="student",
        target_id=student.id,
        changes={"document_id": str(row.id)},
    )
    return {
        "url": f"/api/v1/files/download?t={token}",
        "expires_in": get_settings().file_link_seconds,
    }


# Staff --------------------------------------------------------------------------------

ST_R, ST_W, ST_C = "people.staff.read", "people.staff.manage", "people.staff.read_checks"


async def _staff(db: TenantDB, actor: Actor, staff_id: uuid.UUID, code: str) -> StaffProfile:
    row = await staff.get(db, staff_id)
    if not actor.scope_for(code).covers_school(row.main_school_id):
        raise NotFound(code="record.not_found")
    return row


async def _staff_name(db: TenantDB, row: StaffProfile) -> str | None:
    found = (
        await db.execute(
            select(Person)
            .join(UserAccount, UserAccount.person_id == Person.id)
            .where(UserAccount.id == row.account_id)
        )
    ).scalar_one_or_none()
    return students.full_name(found) if found else None


@router.get("/staff", dependencies=[require(ST_R)])
async def list_staff(
    actor: CurrentActor,
    db: TenantDB,
    school_id: uuid.UUID | None = None,
    department: str | None = None,
    designation: str | None = None,
    include_left: bool = False,
) -> dict[str, object]:
    scope = actor.scope_for(ST_R)
    stmt = (
        select(StaffProfile, Person)
        .join(UserAccount, UserAccount.id == StaffProfile.account_id)
        .join(Person, Person.id == UserAccount.person_id)
    )
    if not scope.org:
        stmt = stmt.where(StaffProfile.main_school_id.in_(scope.schools))
    if school_id:
        stmt = stmt.where(StaffProfile.main_school_id == school_id)
    if department:
        stmt = stmt.where(StaffProfile.department == department)
    if designation:
        stmt = stmt.where(StaffProfile.designation == designation)
    if not include_left:
        stmt = stmt.where(StaffProfile.status != "left")
    rows = (await db.execute(stmt.order_by(StaffProfile.employee_code))).all()
    return {"items": [staff.staff_out(s, students.full_name(p)) for s, p in rows]}


@router.post("/staff", status_code=201, dependencies=[require(ST_W)])
async def add_staff(
    body: StaffIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    await visibility.require_school(actor, ST_W, body.main_school_id)
    settings = await people_settings(request, db, actor, body.main_school_id)
    row = await staff.create(db, body, settings, actor.account_id)
    return staff.staff_out(row, await _staff_name(db, row))


@router.get("/staff/safety-list", dependencies=[require(ST_C)])
async def safety_list(
    actor: CurrentActor, db: TenantDB, school_id: uuid.UUID | None = None
) -> dict[str, object]:
    scope = actor.scope_for(ST_C)
    schools: set[uuid.UUID] | None = None if scope.org else set(scope.schools)
    if school_id:
        await visibility.require_school(actor, ST_C, school_id)
        schools = {school_id}
    return {"items": await staff.safety_list(db, schools), "required": list(staff.REQUIRED_CHECKS)}


@router.get("/staff/{staff_id}", dependencies=[require(ST_R)])
async def get_staff(staff_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    row = await _staff(db, actor, staff_id, ST_R)
    return staff.staff_out(row, await _staff_name(db, row))


@router.patch("/staff/{staff_id}", dependencies=[require(ST_W)])
async def change_staff(
    staff_id: uuid.UUID, body: StaffPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await _staff(db, actor, staff_id, ST_W)
    if body.main_school_id:
        await visibility.require_school(actor, ST_W, body.main_school_id)
    row = await staff.change(db, row, body, actor.account_id)
    return staff.staff_out(row, await _staff_name(db, row))


@router.get("/staff/{staff_id}/checks", dependencies=[require(ST_C)])
async def list_checks(staff_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    row = await _staff(db, actor, staff_id, ST_C)
    return {"items": [staff.check_out(c) for c in await staff.checks(db, row.id)]}


@router.post("/staff/{staff_id}/checks", status_code=201, dependencies=[require(ST_C)])
async def add_check(
    staff_id: uuid.UUID, body: CheckIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await _staff(db, actor, staff_id, ST_C)
    return staff.check_out(await staff.add_check(db, row, body, actor.account_id))


@router.post("/staff/{staff_id}/leave", dependencies=[require(ST_W)])
async def staff_leave(
    staff_id: uuid.UUID, body: LeaveIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await _staff(db, actor, staff_id, ST_W)
    if row.account_id == actor.account_id:
        raise ValidationFailed(
            "Ask another admin to record your own leaving", code="people.leave_self"
        )
    # Leaving ends the account's access, so an owner's leaving is an owner's to record.
    await check_owner_target(db, actor.perms, row.account_id)
    row = await staff.leave(db, row, body.on, body.reason, actor.account_id)
    return staff.staff_out(row, await _staff_name(db, row))


# Leaving, transfer certificates and promotion -----------------------------------------

TC = "people.tc.issue"


@router.post("/students/{student_id}/leave", dependencies=[require(S_W)])
async def student_leave(
    student_id: uuid.UUID, body: StudentLeaveIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, S_W, student_id)
    await visibility.require_school(actor, S_W, student.school_id)
    await leaving.leave(db, student, body.on, body.reason, body.kind, actor.account_id)
    return await _detail(db, actor, student)


@router.get("/students/{student_id}/transfer-certificates", dependencies=[require(S_R)])
async def list_tcs(student_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    student = await visibility.get_visible(db, actor, S_R, student_id)
    rows = (
        await db.execute(
            select(TransferCertificate)
            .where(TransferCertificate.student_id == student.id)
            .order_by(TransferCertificate.created_at)
        )
    ).scalars()
    ids = await _sees_ids(db, actor, student)
    return {"items": [leaving.tc_out(t, ids) for t in rows]}


@router.post(
    "/students/{student_id}/transfer-certificate", status_code=201, dependencies=[require(TC)]
)
async def issue_tc(
    student_id: uuid.UUID, body: TcIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    student = await visibility.get_visible(db, actor, TC, student_id)
    await visibility.require_school(actor, TC, student.school_id)
    settings = await people_settings(request, db, actor, student.school_id)
    row = await leaving.issue_tc(db, student, body, settings, actor.account_id)
    return leaving.tc_out(row, await _sees_ids(db, actor, student))


async def _sees_ids(db: TenantDB, actor: Actor, student: Student | uuid.UUID) -> bool:
    """Whether PEN and APAAR ID show in full on this pupil's certificates."""
    if isinstance(student, uuid.UUID):
        found = await db.get(Student, student)
        assert found is not None
        student = found
    return await visibility.reaches(db, actor, "people.student.read_ids", student)


async def _tc(db: TenantDB, actor: Actor, tc_id: uuid.UUID) -> TransferCertificate:
    row = await leaving.get_tc(db, tc_id)
    await visibility.require_school(actor, TC, row.school_id)
    return row


@router.get("/transfer-certificates/{tc_id}/pdf", dependencies=[require(S_R)])
async def tc_print(tc_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    """The certificate as a PDF, to print, sign and stamp."""
    row = await leaving.get_tc(db, tc_id)
    student = await visibility.get_visible(db, actor, S_R, row.student_id)
    await audit_download(
        db,
        "people.transfer_certificate",
        fmt="pdf",
        target_type="student",
        target_id=row.student_id,
        school_id=row.school_id,
        tc_id=row.id,
    )
    return Response(
        await leaving.tc_pdf(db, row, await _sees_ids(db, actor, student)),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="TC-{row.id}.pdf"'},
    )


@router.post(
    "/transfer-certificates/{tc_id}/duplicate", status_code=201, dependencies=[require(TC)]
)
async def tc_duplicate(tc_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    row = await leaving.duplicate(db, await _tc(db, actor, tc_id), actor.account_id)
    return leaving.tc_out(row, await _sees_ids(db, actor, row.student_id))


@router.post("/transfer-certificates/{tc_id}/cancel", dependencies=[require(TC)])
async def tc_cancel(
    tc_id: uuid.UUID, body: TcCancelIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await _tc(db, actor, tc_id)
    await leaving.cancel(db, row, body.reason)
    ids = await _sees_ids(db, actor, row.student_id)
    out: dict[str, Any] = {"cancelled": leaving.tc_out(row, ids)}
    if body.reissue:
        student = await db.get(Student, row.student_id)
        assert student is not None
        settings = await people_settings(request, db, actor, student.school_id)
        again = TcIn(
            dues_cleared=True,
            **{
                k: row.fields.get(k)
                for k in ("reason_for_leaving", "games_and_activities", "remarks")
            },
            conduct=row.fields.get("conduct") or "Good",
            qualified_for_promotion=row.fields.get("qualified_for_promotion") or "not_applicable",
        )
        out["reissued"] = leaving.tc_out(
            await leaving.issue_tc(
                db, student, again, settings, actor.account_id, reissue_of=row.id
            ),
            ids,
        )
    return out


@router.post("/years/{year_id}/promote", dependencies=[require("people.student.promote")])
async def promote(
    year_id: uuid.UUID, body: PromoteIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Dry run by default: the classes, where each moves, and how many pupils move, are held
    back, pass out or wait unplaced. With no rollover yet the dry run previews it."""
    not_during_support(actor)
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    await visibility.require_school(actor, "people.student.promote", year.school_id)
    to_year: AcademicYear | None = None
    if body.to_year_id is not None:
        to_year = await db.get(AcademicYear, body.to_year_id)
        if to_year is None:
            raise NotFound(code="record.not_found")
    else:
        rolled = (
            await db.execute(
                select(PromotionMap.to_year_id).where(PromotionMap.from_year_id == year.id).limit(1)
            )
        ).scalar_one_or_none()
        to_year = await db.get(AcademicYear, rolled) if rolled else None
    settings = await people_settings(request, db, actor, year.school_id)
    choices = leaving.Choices(
        detain=set(body.detain),
        promote_anyway=set(body.promote_anyway),
        leaving_class_ids=set(body.leaving_class_ids),
        early_reason=body.early_reason,
        last_class=settings.last_class,
    )
    return await leaving.promote(db, year, to_year, choices, body.dry_run, actor.account_id)


# Import and export --------------------------------------------------------------------


@router.post("/import", dependencies=[require("people.import")])
async def import_students(
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    year_id: uuid.UUID,
    check_only: bool = True,
    background: bool = False,
) -> dict[str, Any]:
    """The CSV or Excel file is the raw request body. With check_only false, every row is
    saved or none. With background=true the file is kept for a job (202), which checks or
    saves it and answers the same, followed at GET /jobs/{id}."""
    not_during_support(actor)
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    await visibility.require_school(actor, "people.import", year.school_id)
    await visibility.require_school(actor, S_W, year.school_id)
    raw = await _read_body(request)
    settings = await people_settings(request, db, actor, year.school_id)
    if background:
        sheets.read_rows(raw)  # an unreadable or oversized file is refused at once
        upload = await job_files.keep_upload(
            db, actor.org_id, year.school_id, raw, "students-import", actor.account_id
        )
        return await job_actor.start(
            db,
            actor,
            response,
            people_jobs.IMPORT,
            {
                "year_id": str(year.id),
                "check_only": check_only,
                "settings": settings.model_dump(mode="json"),
                **upload,
            },
            year.school_id,
        )
    return await people_jobs.student_import(db, year, raw, check_only, settings, actor.account_id)


@router.get("/import/template", dependencies=[require("people.import")])
async def import_template(format: Literal["xlsx", "csv"] = "xlsx") -> Response:
    """A file with the import's columns and one sample row."""
    header, rows = sheet_export.template()
    return sheets.download(header, rows, "students-import-template", format, "Students")


@router.get("/exports/students", dependencies=[require(S_R)])
async def export_students(
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    year_id: uuid.UUID,
    section_id: uuid.UUID | None = None,
    format: Literal["xlsx", "csv"] = "xlsx",
    background: bool = False,
) -> Any:
    """The year's students in the import's columns. Phones and category only for staff who
    may see them. With background=true the file is made by a job (202)."""
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    if section_id is None:
        await visibility.require_school(actor, "people.export", year.school_id)
    if background:
        params = {"year_id": str(year.id), "section_id": str(section_id or ""), "format": format}
        return await job_actor.start(
            db, actor, response, people_jobs.EXPORT_STUDENTS, params, year.school_id
        )
    data, name, media, _n = await people_jobs.students_file(db, actor, year, section_id, format)
    return _file(data, name, media)


@router.post("/exports/udise", dependencies=[require("people.export")])
async def export_udise(
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    year_id: uuid.UUID,
    include_aadhaar: bool = False,
    background: bool = False,
) -> dict[str, Any]:
    not_during_support(actor)
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    await people_jobs.check_udise(actor, year, include_aadhaar)
    if background:
        params = {"year_id": str(year.id), "include_aadhaar": include_aadhaar}
        return await job_actor.start(
            db, actor, response, people_jobs.EXPORT_UDISE, params, year.school_id
        )
    data, name, count = await people_jobs.udise_file(db, year, include_aadhaar)
    f = await storage.save_generated(
        db, actor.org_id, year.school_id, data, name, "text/csv", actor.account_id
    )
    token = storage.link_token(actor.org_id, f.id, actor.account_id)
    return {
        "rows": count,
        "url": f"/api/v1/files/download?t={token}",
        "expires_in": get_settings().file_link_seconds,
    }


# Privacy: consents, APAAR and families' data requests -----------------------------------

PRIV = "people.privacy.manage"


async def _year(db: TenantDB, actor: Actor, code: str, year_id: uuid.UUID) -> AcademicYear:
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    await visibility.require_school(actor, code, year.school_id)
    return year


@router.get("/consents", dependencies=[require(G_R)])
async def consent_overview(
    actor: CurrentActor,
    db: TenantDB,
    year_id: uuid.UUID,
    format: Literal["json", "xlsx", "csv"] = "json",
) -> Any:
    """Each student of the year with the family's latest answer for every purpose."""
    year = await _year(db, actor, G_R, year_id)
    table = await privacy.consent_table(db, year.school_id, year.id)
    if format == "json":
        return {"purposes": list(documents.PURPOSES), "items": table}
    word = {True: "Given", False: "Refused", None: "Not asked"}
    header = [
        "Admission no.",
        "Student",
        *[p.replace("_", " ").title() for p in documents.PURPOSES],
    ]
    rows = [
        [t["admission_number"], t["name"], *[word[t["consents"][p]] for p in documents.PURPOSES]]
        for t in table
    ]
    await audit_download(
        db,
        "people.consents",
        fmt=format,
        target_type="academic_year",
        target_id=year.id,
        rows=len(rows),
        school_id=year.school_id,
    )
    return sheets.download(header, rows, f"consents-{year.name}", format, "Consents")


@router.get("/exports/apaar", dependencies=[require("people.export")])
async def export_apaar(
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    year_id: uuid.UUID,
    format: Literal["xlsx", "csv"] = "xlsx",
    background: bool = False,
) -> Any:
    """The APAAR checklist: what ID creation on the UDISE+ portal asks for, per student, and
    what is still missing. Aadhaar shows its last four digits only. With background=true
    the file is made by a job (202)."""
    year = await _year(db, actor, "people.export", year_id)
    if background:
        params = {"year_id": str(year.id), "format": format}
        return await job_actor.start(
            db, actor, response, people_jobs.EXPORT_APAAR, params, year.school_id
        )
    data, name, media, _n = await people_jobs.apaar_file(db, year, format)
    return _file(data, name, media)


@router.post("/imports/apaar", dependencies=[require(S_W)])
async def import_apaar(
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    school_id: uuid.UUID,
    response: Response,
    check_only: bool = True,
    background: bool = False,
) -> dict[str, Any]:
    """APAAR IDs from the UDISE+ portal, as Excel or CSV with admission_number and apaar_id.
    With background=true a job checks or saves the file (202)."""
    not_during_support(actor)
    await visibility.require_school(actor, S_W, school_id)
    raw = await _read_body(request)
    rows = sheets.read_rows(raw)
    if background:
        upload = await job_files.keep_upload(
            db, actor.org_id, school_id, raw, "apaar-import", actor.account_id
        )
        params = {"school_id": str(school_id), "check_only": check_only, **upload}
        return await job_actor.start(
            db, actor, response, people_jobs.APAAR_IMPORT, params, school_id
        )
    return await privacy.apaar_import(db, school_id, rows, save=not check_only)


@router.get("/data-requests", dependencies=[require(PRIV)])
async def list_data_requests(
    actor: CurrentActor,
    db: TenantDB,
    school_id: uuid.UUID,
    status: Literal["open", "done", "refused"] | None = None,
) -> dict[str, Any]:
    await visibility.require_school(actor, PRIV, school_id)
    stmt = (
        select(DataRequest, Person)
        .join(Student, Student.id == DataRequest.student_id)
        .join(Person, Person.id == Student.person_id)
        .where(DataRequest.school_id == school_id)
    )
    if status:
        stmt = stmt.where(DataRequest.status == status)
    rows = await db.execute(stmt.order_by(DataRequest.status != "open", DataRequest.due_on))
    return {
        "items": [
            privacy.request_out(r, students.full_name(p), staff=True) for r, p in rows.all()[:500]
        ]
    }


async def _request(db: TenantDB, actor: Actor, request_id: uuid.UUID) -> DataRequest:
    r = await db.get(DataRequest, request_id)
    if r is None or not actor.scope_for(PRIV).covers_school(r.school_id):
        raise NotFound(code="record.not_found")
    return r


@router.post("/data-requests/{request_id}/copy", dependencies=[require(PRIV)])
async def make_data_copy(
    request_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Builds the copy of the child's data for the family to download."""
    not_during_support(actor)
    r = await _request(db, actor, request_id)
    student = await db.get(Student, r.student_id)
    assert student is not None
    await privacy.prepare_copy(db, r, student, actor.account_id)
    return privacy.request_out(r, staff=True)


class DataAnswerIn(BaseModel):
    status: Literal["done", "refused"]
    response: str = Field(min_length=3, max_length=1000)


@router.post("/data-requests/{request_id}/answer", dependencies=[require(PRIV)])
async def answer_data_request(
    request_id: uuid.UUID, body: DataAnswerIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    r = await _request(db, actor, request_id)
    await privacy.decide(db, r, body.status, body.response, actor.account_id)
    return privacy.request_out(r, staff=True)


@router.post("/data-requests/{request_id}/erasure-plan", dependencies=[require(PRIV)])
async def plan_erasure(request_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """What a deletion request would erase, what the school must keep and why, and what
    stops it now. A second person approves it."""
    not_during_support(actor)
    r = await _request(db, actor, request_id)
    student = await db.get(Student, r.student_id)
    assert student is not None
    await privacy.plan_erasure(db, r, student, actor.account_id)
    return privacy.request_out(r, staff=True)


class ErasureApproveIn(BaseModel):
    fingerprint: str = Field(min_length=64, max_length=64)
    response: str = Field(min_length=3, max_length=1000)


@router.post("/data-requests/{request_id}/erasure-approve", dependencies=[require(PRIV)])
async def approve_erasure(
    request_id: uuid.UUID, body: ErasureApproveIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """The second person approves the plan they read, and the erasure runs."""
    not_during_support(actor)
    r = await _request(db, actor, request_id)
    student = await db.get(Student, r.student_id)
    assert student is not None
    await privacy.approve_erasure(db, r, student, body.fingerprint, body.response, actor.account_id)
    return privacy.request_out(r, staff=True)


class LegalHoldIn(BaseModel):
    reason: str = Field(min_length=5, max_length=300)


@router.get("/legal-holds", dependencies=[require(PRIV)])
async def list_legal_holds(
    actor: CurrentActor, db: TenantDB, school_id: uuid.UUID
) -> dict[str, Any]:
    await visibility.require_school(actor, PRIV, school_id)
    rows = await db.execute(
        select(Student, Person)
        .join(Person, Person.id == Student.person_id)
        .where(Student.school_id == school_id, Student.legal_hold_reason.is_not(None))
        .order_by(Student.legal_hold_at)
    )
    return {"items": [privacy.hold_out(st, students.full_name(p)) for st, p in rows.all()]}


async def _hold_student(db: TenantDB, actor: Actor, student_id: uuid.UUID) -> Student:
    student = await db.get(Student, student_id)
    if student is None or not actor.scope_for(PRIV).covers_school(student.school_id):
        raise NotFound(code="record.not_found")
    return student


@router.put("/students/{student_id}/legal-hold", dependencies=[require(PRIV)])
async def place_legal_hold(
    student_id: uuid.UUID, body: LegalHoldIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """A legal hold (a court case, a police or board inquiry) stops any deletion."""
    not_during_support(actor)
    student = await _hold_student(db, actor, student_id)
    await privacy.set_legal_hold(db, student, body.reason, actor.account_id)
    person = await db.get(Person, student.person_id)
    assert person is not None
    return privacy.hold_out(student, students.full_name(person))


@router.delete("/students/{student_id}/legal-hold", dependencies=[require(PRIV)])
async def lift_legal_hold(
    student_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    student = await _hold_student(db, actor, student_id)
    await privacy.set_legal_hold(db, student, None, actor.account_id)
    person = await db.get(Person, student.person_id)
    assert person is not None
    return privacy.hold_out(student, students.full_name(person))
