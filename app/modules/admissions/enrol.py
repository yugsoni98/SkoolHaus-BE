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
from app.modules.people import gov_ids, guardians, matching
from app.modules.people.matching import readmit
from app.modules.people.models import PersonDocument, Student
from app.modules.people.schemas import EnrolmentIn, GuardianIn, StudentIn
from app.modules.people.settings import PeopleSettings
from app.modules.people.students import create, set_identity


async def enrol(
    db: AsyncSession,
    app: Application,
    section_id: uuid.UUID,
    admission_date: date | None,
    settings: PeopleSettings,
    exception_reason: str | None,
    board_reference: str | None,
    actor_id: uuid.UUID | None,
    link_student_id: uuid.UUID | None = None,
    create_anyway_reason: str | None = None,
) -> Student:
    """Admit the child. When they look like a pupil the school already has (see
    people.matching), staff either link the application to that pupil, who is admitted
    again on their own record, or give a reason to create a new one anyway."""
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
    c = gov_ids.open_json(app.child)
    matches = await matching.find_existing(
        db,
        app.school_id,
        c["first_name"],
        c.get("last_name"),
        date.fromisoformat(str(c["birth_date"])),
        [g["phone"] for g in app.guardians if g.get("phone")],
        pen=c.get("pen"),
        apaar_id=c.get("apaar_id"),
    )
    place = EnrolmentIn(
        section_id=section.id,
        joined_on=admission_date,
        rte=app.pool == "rte",
        previous_status=c.get("previous_status"),
        exception_reason=exception_reason,
        board_reference=board_reference,
    )
    if link_student_id is not None:
        student = await _link(db, app, link_student_id, place, actor_id)
    else:
        matching.guard(matches, create_anyway_reason)
        student = await _new_student(db, app, place, admission_date, settings, actor_id)
        await matching.record_override(db, student, matches, create_anyway_reason)
    for i, g in enumerate(app.guardians):
        # A sibling's guardian is reused only when phone, name and relation all match.
        await guardians.attach(
            db,
            student,
            GuardianIn(
                first_name=g["first_name"],
                last_name=g.get("last_name"),
                phones=[g["phone"]] if g.get("phone") else [],
                email=g.get("email"),
                occupation=g.get("occupation"),
            ),
            g["relation"],
            i == 0 and link_student_id is None,  # a linked pupil keeps their first contact
            "admission",
            actor_id,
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
    app = locked
    app.status, app.student_id = "enrolled", student.id
    await db.flush()
    await _log(db, app, before, "enrolled", None, actor_id)
    await audit(
        db,
        "admissions.application.enrolled",
        target_type="application",
        target_id=app.id,
        changes={
            "student_id": str(student.id),
            "documents_moved": moved,
            "rte": app.pool == "rte",
            "linked_to_existing": link_student_id is not None,
        },
    )
    return student


async def _new_student(
    db: AsyncSession,
    app: Application,
    place: EnrolmentIn,
    admission_date: date | None,
    settings: PeopleSettings,
    actor_id: uuid.UUID | None,
) -> Student:
    c = gov_ids.open_json(app.child)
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
        enrolment=place,
    )
    student, _ = await create(db, body, settings, actor_id)
    if c.get("pen") or c.get("apaar_id"):
        await set_identity(db, student, None, False, None, c.get("pen"), c.get("apaar_id"))
    return student


async def _link(
    db: AsyncSession,
    app: Application,
    student_id: uuid.UUID,
    place: EnrolmentIn,
    actor_id: uuid.UUID | None,
) -> Student:
    """The application is for a pupil already on record: admit them again on that record."""
    student = await db.get(Student, student_id)
    if student is None or student.school_id != app.school_id:
        raise ValidationFailed("That pupil isn't in this school", code="admissions.link_student")
    earlier = (
        await db.execute(
            select(Application.application_number).where(
                Application.cycle_id == app.cycle_id,
                Application.student_id == student.id,
                Application.id != app.id,
            )
        )
    ).scalar_one_or_none()
    if earlier is not None:
        raise Conflict(
            f"This pupil was already admitted in this cycle through application {earlier}",
            code="admissions.already_admitted_in_cycle",
        )
    await readmit(
        db, student, place, f"Application {app.application_number}", "admission", actor_id
    )
    return student
