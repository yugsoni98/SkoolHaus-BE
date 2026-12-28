"""/api/v1/me/children: a guardian's own children, with their class and school."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.access.actor import CurrentActor, self_only
from app.modules.identity.models import Person
from app.modules.people import guardians, students
from app.modules.people.models import Enrolment, Guardian, Student, StudentGuardian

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
