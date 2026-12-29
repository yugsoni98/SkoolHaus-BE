"""/api/v1/me/children and /me/schools: a guardian's own children, and the schools the
signed-in person belongs to, with each school's own logo."""

import uuid

from fastapi import APIRouter, Response
from sqlalchemy import select

from app.core.files import storage
from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.access.actor import CurrentActor, self_only
from app.modules.identity.models import Person
from app.modules.people import guardians, students
from app.modules.people.models import Enrolment, Guardian, StaffProfile, Student, StudentGuardian
from app.modules.platform import logo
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
        storage.read(f),
        media_type=f.content_type,
        headers={
            "Cache-Control": "private, max-age=3600",
            "ETag": f'"{f.id}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
