"""An accepted application becomes a student, guardians, documents and a first enrolment, in
one transaction. A missing transfer or birth certificate never blocks this up to class 8."""

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import Conflict, ValidationFailed
from app.modules.academic.models import SchoolClass, Section
from app.modules.admissions.models import Application
from app.modules.admissions.service import _log
from app.modules.audit.writer import audit
from app.modules.people import guardians
from app.modules.people.models import Guardian, PersonDocument, Student
from app.modules.people.schemas import EnrolmentIn, GuardianIn, LinkIn, StudentIn
from app.modules.people.settings import PeopleSettings
from app.modules.people.students import create


async def enrol(
    db: AsyncSession,
    app: Application,
    section_id: uuid.UUID,
    admission_date: date | None,
    settings: PeopleSettings,
    exception_reason: str | None,
    board_reference: str | None,
    actor_id: uuid.UUID | None,
) -> Student:
    # Lock the application first, so two clicks on Admit can't make two students.
    locked = (
        await db.execute(
            select(Application)
            .where(Application.id == app.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    if locked.status == "enrolled" or locked.student_id is not None:
        raise Conflict(
            "This application has already been admitted", code="admissions.already_enrolled"
        )
    if locked.status != "accepted":
        raise Conflict("Only an accepted offer can be enrolled", code="admissions.not_accepted")
    section = await db.get(Section, section_id)
    if section is None or section.school_id != app.school_id:
        raise ValidationFailed("That section isn't in this school", code="people.section")
    cls = await db.get(SchoolClass, section.class_id)
    assert cls is not None
    if cls.grade_level != app.grade_level:
        raise ValidationFailed(
            "Place the child in a section of the class they applied for",
            code="admissions.wrong_class",
        )
    c = app.child
    body = StudentIn(
        school_id=app.school_id,
        first_name=c["first_name"],
        middle_name=c.get("middle_name"),
        last_name=c.get("last_name"),
        birth_date=c["birth_date"],
        gender=c["gender"],
        admission_date=admission_date,
        social_category=c.get("social_category"),
        ews=c.get("ews"),
        cwsn=c.get("cwsn"),
        enrolment=EnrolmentIn(
            section_id=section.id,
            joined_on=admission_date,
            rte=app.pool == "rte",
            previous_status=c.get("previous_status"),
            exception_reason=exception_reason,
            board_reference=board_reference,
        ),
    )
    student, _ = await create(db, body, settings, actor_id)
    for i, g in enumerate(app.guardians):
        existing: Guardian | None = None
        if g.get("phone"):
            found = await guardians.find_by_phone(db, g["phone"])
            existing = found[0] if found else None  # a sibling's guardian already on record
        if existing is None:
            existing = await guardians.create(
                db,
                app.org_id,
                GuardianIn(
                    first_name=g["first_name"],
                    last_name=g.get("last_name"),
                    phones=[g["phone"]] if g.get("phone") else [],
                    email=g.get("email"),
                    occupation=g.get("occupation"),
                ),
                actor_id,
            )
        await guardians.link(
            db, student, existing, LinkIn(relation=g["relation"], is_primary=i == 0), actor_id
        )
    docs = (
        await db.execute(
            select(PersonDocument).where(
                PersonDocument.subject_type == "application", PersonDocument.subject_id == app.id
            )
        )
    ).scalars()
    moved = 0
    for d in docs:
        d.subject_type, d.subject_id = "student", student.id
        moved += 1
    before = app.status
    app.status, app.student_id = "enrolled", student.id
    await db.flush()
    await _log(db, app, before, "enrolled", None, actor_id)
    await audit(
        db,
        "admissions.application.enrolled",
        target_type="application",
        target_id=app.id,
        changes={"student_id": str(student.id), "documents_moved": moved, "rte": app.pool == "rte"},
    )
    return student
