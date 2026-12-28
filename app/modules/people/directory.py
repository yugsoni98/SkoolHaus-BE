"""Short facts about pupils for lists and reports: name, admission number, class."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.identity.models import Person
from app.modules.people.models import Enrolment, Student
from app.modules.people.students import full_name


async def who(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, dict[str, str]]:
    """Name, admission number and current class of each student."""
    if not ids:
        return {}
    out: dict[uuid.UUID, dict[str, str]] = {}
    for s, p in (
        await db.execute(
            select(Student, Person)
            .join(Person, Person.id == Student.person_id)
            .where(Student.id.in_(ids))
        )
    ).all():
        out[s.id] = {"name": full_name(p), "admission": s.admission_number, "class": ""}
    for e, c, sec in (
        await db.execute(
            select(Enrolment, SchoolClass, Section)
            .join(SchoolClass, SchoolClass.id == Enrolment.class_id)
            .join(Section, Section.id == Enrolment.section_id)
            .join(AcademicYear, AcademicYear.id == Enrolment.year_id)
            .where(Enrolment.student_id.in_(ids))
            .order_by(AcademicYear.start_date)
        )
    ).all():
        out[e.student_id]["class"] = (sec.display_name or {}).get("en") or c.name.get("en", "")
    return out
