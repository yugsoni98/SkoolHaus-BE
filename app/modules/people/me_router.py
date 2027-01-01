"""/api/v1/me/children and /me/schools: a guardian's own children, and the schools the
signed-in person belongs to, with each school's own logo."""

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.files import storage
from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.access.actor import CurrentActor, not_during_support, self_only
from app.modules.audit.writer import audit
from app.modules.identity.models import Person
from app.modules.people import documents, guardians, privacy, students
from app.modules.people.models import (
    DataRequest,
    Enrolment,
    Guardian,
    StaffProfile,
    Student,
    StudentGuardian,
)
from app.modules.people.settings import PeopleSettings
from app.modules.platform import logo, settings_store
from app.modules.platform.models import School

router = APIRouter()


@router.get("/children", dependencies=[self_only()])
async def my_children(actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    rows = (
        await db.execute(
            select(Student, Person, StudentGuardian)
            .join(Person, Person.id == Student.person_id)
            .join(StudentGuardian, StudentGuardian.student_id == Student.id)
            .where(
                Student.id.in_(guardians.child_ids_stmt(actor.account_id)),
                StudentGuardian.guardian_id.in_(
                    select(Guardian.id).where(Guardian.account_id == actor.account_id)
                ),
            )
            .order_by(Person.birth_date)
        )
    ).all()
    items = []
    for s, p, link in rows:
        cur = (
            await db.execute(
                select(Enrolment, SchoolClass, Section)
                .join(SchoolClass, SchoolClass.id == Enrolment.class_id)
                .join(Section, Section.id == Enrolment.section_id)
                .join(AcademicYear, AcademicYear.id == Enrolment.year_id)
                .where(Enrolment.student_id == s.id, AcademicYear.status == "active")
            )
        ).first()
        items.append(
            {
                "id": str(s.id),
                "school_id": str(s.school_id),
                "name": students.full_name(p),
                "admission_number": s.admission_number,
                "relation": link.relation,
                "class": cur[1].name if cur else None,
                "section": cur[2].display_name if cur else None,
                "roll_number": cur[0].roll_number if cur else None,
            }
        )
    return {"items": items}


async def _my_school_ids(db: TenantDB, actor: CurrentActor) -> set[uuid.UUID] | None:
    """The schools this person may see the name and logo of; None means every school of the
    organisation."""
    scope = actor.scope_for("platform.school.read")
    if scope.org:
        return None
    # A staff member's own school, even before any role is given
    own = set(
        (
            await db.execute(
                select(StaffProfile.main_school_id).where(
                    StaffProfile.account_id == actor.account_id
                )
            )
        ).scalars()
    )
    return (
        set(scope.schools)
        | set(scope.section_schools)
        | own
        | await guardians.child_schools(db, actor.account_id)
    )


@router.get("/schools", dependencies=[self_only()])
async def my_schools(actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    """Each school's own name and logo, which the app shows in place of its own brand."""
    ids = await _my_school_ids(db, actor)
    stmt = select(School).order_by(School.code)
    if ids is not None:
        stmt = stmt.where(School.id.in_(ids))
    items = []
    for sc in (await db.execute(stmt)).scalars():
        f = await logo.logo_file(db, sc)
        b = sc.branding or {}
        items.append(
            {
                "id": str(sc.id),
                "code": sc.code,
                "name": sc.name,
                "short_name": sc.short_name or {},
                "logo_version": str(f.id) if f else None,
                "primary": b.get("primary"),
                "accent": b.get("accent"),
            }
        )
    return {"items": items}


@router.get("/schools/{school_id}/logo", dependencies=[self_only()])
async def my_school_logo(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    ids = await _my_school_ids(db, actor)
    school = await db.get(School, school_id)
    if school is None or (ids is not None and school_id not in ids):
        raise NotFound(code="platform.school_not_found")
    f = await logo.logo_file(db, school)
    if f is None:
        raise NotFound(code="platform.logo_not_found")
    return Response(
        await storage.read(f),
        media_type=f.content_type,
        headers={
            "Cache-Control": "private, max-age=3600",
            "ETag": f'"{f.id}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


# Privacy: a family's consents and data requests -----------------------------------------


async def _mine(db: TenantDB, actor: Any) -> list[tuple[Student, Person]]:
    from app.modules.people.visibility import own_student_ids

    return list(
        (
            await db.execute(
                select(Student, Person)
                .join(Person, Person.id == Student.person_id)
                .where(Student.id.in_(own_student_ids(actor)))
                .order_by(Person.birth_date)
            )
        ).all()
    )


async def _my_guardian(
    db: TenantDB, account_id: uuid.UUID, student_id: uuid.UUID
) -> Guardian | None:
    return (
        await db.execute(
            select(Guardian)
            .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
            .where(
                Guardian.account_id == account_id,
                StudentGuardian.student_id == student_id,
                StudentGuardian.restriction.is_(None),
            )
        )
    ).scalar_one_or_none()


@router.get("/privacy", dependencies=[self_only()])
async def my_privacy(actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """For each child: the consents on record and the family's data requests. Only a
    guardian records consent; a pupil sees it."""
    out = []
    for st, p in await _mine(db, actor):
        reqs = (
            await db.execute(
                select(DataRequest)
                .where(DataRequest.student_id == st.id, DataRequest.account_id == actor.account_id)
                .order_by(DataRequest.created_at.desc())
            )
        ).scalars()
        out.append(
            {
                "student_id": str(st.id),
                "name": students.full_name(p),
                "can_consent": await _my_guardian(db, actor.account_id, st.id) is not None,
                "consents": await documents.consents(db, st.id),
                "requests": [privacy.request_out(r) for r in reqs],
            }
        )
    return {"children": out, "purposes": list(documents.PURPOSES)}


class MyConsentIn(BaseModel):
    student_id: uuid.UUID
    purpose: Literal["apaar", "photo_public", "third_party_sharing", "marketing", "whatsapp"]
    given: bool


@router.post("/consents", status_code=201, dependencies=[self_only()])
async def my_consent(body: MyConsentIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """A guardian gives or withdraws a consent from the app. Each answer is kept."""
    not_during_support(actor)
    st = await db.get(Student, body.student_id)
    g = await _my_guardian(db, actor.account_id, body.student_id)
    if st is None or g is None:
        raise NotFound(code="record.not_found")
    await documents.record_consent(
        db, st, g.id, body.purpose, body.given, "app", None, actor.account_id
    )
    return await documents.consents(db, st.id)


class MyDataRequestIn(BaseModel):
    student_id: uuid.UUID
    kind: Literal["copy", "correction", "erasure"]
    detail: str | None = Field(default=None, max_length=1000)


@router.post("/data-requests", status_code=201, dependencies=[self_only()])
async def my_data_request(
    body: MyDataRequestIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    mine = {s.id: s for s, _ in await _mine(db, actor)}
    st = mine.get(body.student_id)
    if st is None:
        raise NotFound(code="record.not_found")
    s: PeopleSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, st.school_id, "people"
    )
    r = await privacy.ask(db, st, actor.account_id, body.kind, body.detail, s.data_request_days)
    return privacy.request_out(r)


@router.get("/data-requests/{request_id}/copy", dependencies=[self_only()])
async def my_data_copy(request_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """A short-lived link to the data copy, for the account that asked for it."""
    r = await db.get(DataRequest, request_id)
    if r is None or r.account_id != actor.account_id or r.copy_file_id is None:
        raise NotFound(code="record.not_found")
    if r.status != "done":
        raise NotFound(code="record.not_found")
    token = storage.link_token(actor.org_id, r.copy_file_id, actor.account_id)
    await audit(
        db,
        "people.data_request.copy_downloaded",
        target_type="student",
        target_id=r.student_id,
        changes={"request_id": str(r.id)},
    )
    return {"url": f"/api/v1/files/download?t={token}"}
