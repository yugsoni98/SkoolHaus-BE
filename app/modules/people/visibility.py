"""Which students an actor reaches for a code: the whole school, the sections they teach in an
active year, or their own records (a student's own, a guardian's children)."""

import uuid
from typing import Any

from sqlalchemy import false, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import NotFound
from app.modules.academic.models import AcademicYear
from app.modules.access.actor import Actor
from app.modules.identity.models import UserAccount
from app.modules.people.models import Enrolment, Student


def own_student_ids(actor: Actor) -> Any:
    """Student ids that belong to the actor themselves. Guardians are added in guardians.py."""
    from app.modules.people import guardians  # late import: guardians imports this module

    mine = (
        select(Student.id)
        .join(UserAccount, UserAccount.person_id == Student.person_id)
        .where(UserAccount.id == actor.account_id)
    )
    return mine.union(guardians.child_ids_stmt(actor.account_id))


def section_student_ids(sections: frozenset[uuid.UUID]) -> Any:
    return (
        select(Enrolment.student_id)
        .join(AcademicYear, AcademicYear.id == Enrolment.year_id)
        .where(Enrolment.section_id.in_(sections), AcademicYear.status == "active")
    )


def condition(actor: Actor, code: str) -> Any:
    scope = actor.scope_for(code)
    if scope.org:
        return true()
    parts = []
    if scope.schools:
        parts.append(Student.school_id.in_(scope.schools))
    if scope.sections:
        parts.append(Student.id.in_(section_student_ids(scope.sections)))
    if scope.own:
        parts.append(Student.id.in_(own_student_ids(actor)))
    return or_(*parts) if parts else false()


async def reaches(db: AsyncSession, actor: Actor, code: str, student: Student) -> bool:
    if not actor.has(code):
        return False
    scope = actor.scope_for(code)
    if scope.covers_school(student.school_id):
        return True
    found = await db.execute(
        select(Student.id).where(Student.id == student.id, condition(actor, code))
    )
    return found.first() is not None


async def get_visible(db: AsyncSession, actor: Actor, code: str, student_id: uuid.UUID) -> Student:
    student = await db.get(Student, student_id)
    if student is None or not await reaches(db, actor, code, student):
        raise NotFound(code="record.not_found")
    return student


async def require_school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    if not actor.scope_for(code).covers_school(school_id):
        raise NotFound(code="record.not_found")
