"""Finding a pupil the school already has, and admitting a pupil who left again.

An admission (typed by staff or from an application) first looks for the same child on
record: the same name and date of birth with a guardian phone in common, or the same
Aadhaar, PEN or APAAR ID. When one is found, staff link the admission to that pupil (their
record and history stay, with a new place) or create a new record anyway with a reason,
which the audit log keeps."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.crypto import clean_aadhaar, decrypt_field
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, ValidationFailed
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.academic.years import require_open
from app.modules.audit.writer import audit
from app.modules.identity.models import Person
from app.modules.identity.normalise import normalise_phone
from app.modules.people import gov_ids
from app.modules.people.guardians import name_key
from app.modules.people.models import Enrolment, Guardian, Student, StudentGuardian
from app.modules.people.schemas import EnrolmentIn
from app.modules.people.students import (
    current_enrolment,
    enrol,
    enrolment_out,
    full_name,
    take_seat,
)


def _phones(raw: list[str]) -> set[str]:
    out = set()
    for p in raw:
        try:
            out.add(normalise_phone(p))
        except ValidationFailed:
            continue  # a number that isn't one can't match anyone
    return out


async def find_existing(
    db: AsyncSession,
    school_id: uuid.UUID,
    first_name: str,
    last_name: str | None,
    birth_date: date | None,
    phones: list[str],
    aadhaar: str | None = None,
    pen: str | None = None,
    apaar_id: str | None = None,
) -> list[dict[str, Any]]:
    """Pupils of this school who look like the child being admitted, with the reasons."""
    reasons: dict[uuid.UUID, set[str]] = {}
    wanted = _phones(phones)
    if birth_date is not None and wanted:
        key = name_key(first_name, last_name)
        rows = (
            await db.execute(
                select(Student.id, Person.first_name, Person.last_name, Guardian.phones)
                .join(Person, Person.id == Student.person_id)
                .join(StudentGuardian, StudentGuardian.student_id == Student.id)
                .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
                .where(Student.school_id == school_id, Person.birth_date == birth_date)
            )
        ).all()
        for sid, first, last, their_phones in rows:
            if name_key(first, last) == key and wanted & set(their_phones or []):
                reasons.setdefault(sid, set()).add("name_birth_phone")
    if pen:
        for sid in (
            await db.execute(
                select(Student.id).where(Student.school_id == school_id, gov_ids.pen_is(pen))
            )
        ).scalars():
            reasons.setdefault(sid, set()).add("pen")
    if apaar_id:
        for sid in (
            await db.execute(
                select(Student.id).where(Student.school_id == school_id, gov_ids.apaar_is(apaar_id))
            )
        ).scalars():
            reasons.setdefault(sid, set()).add("apaar")
    if aadhaar:
        try:
            digits = clean_aadhaar(aadhaar)
        except ValueError:
            digits = None
        if digits:
            held = (
                await db.execute(
                    select(Student.id, Student.aadhaar_enc).where(
                        Student.school_id == school_id, Student.aadhaar_last4 == digits[-4:]
                    )
                )
            ).all()
            for sid, enc in held:
                try:
                    same = enc is not None and decrypt_field(enc) == digits
                except Exception:  # an unreadable old value matches nothing
                    same = False
                if same:
                    reasons.setdefault(sid, set()).add("aadhaar")
    out = []
    for sid, why in reasons.items():
        student = await db.get(Student, sid)
        assert student is not None
        person = await db.get(Person, student.person_id)
        assert person is not None
        place = await current_enrolment(db, sid)
        cls = await db.get(SchoolClass, place.class_id) if place else None
        out.append(
            {
                "student_id": str(sid),
                "name": full_name(person),
                "admission_number": student.admission_number,
                "birth_date": person.birth_date.isoformat() if person.birth_date else None,
                "status": student.status,
                "left_on": student.left_on.isoformat() if student.left_on else None,
                "last_class": (cls.name or {}).get("en") if cls else None,
                "reasons": sorted(why),
            }
        )
    return sorted(out, key=lambda m: (m["status"] != "left", m["name"]))


def guard(matches: list[dict[str, Any]], create_anyway_reason: str | None) -> None:
    """Stop an admission that looks like an existing pupil unless staff gave a reason to
    make a new record anyway."""
    if matches and not create_anyway_reason:
        raise Conflict(
            "This looks like a pupil the school already has. Link the admission to that "
            "pupil, or give a reason to create a new record anyway.",
            code="people.possible_duplicate",
            details={"matches": matches},
        )


async def record_override(
    db: AsyncSession, student: Student, matches: list[dict[str, Any]], reason: str | None
) -> None:
    """A new record made although it looked like an existing pupil: who, why and which."""
    if not matches:
        return
    await audit(
        db,
        "people.student.duplicate_created",
        target_type="student",
        target_id=student.id,
        school_id=student.school_id,
        changes={"reason": reason, "matched_students": [m["student_id"] for m in matches]},
    )


async def readmit(
    db: AsyncSession,
    student: Student,
    body: EnrolmentIn,
    reason: str | None,
    source: str,
    actor_id: uuid.UUID | None,
) -> Enrolment:
    """Admit a pupil again on their own record. One who left (or passed out) becomes a pupil
    again with a new place; their old places, results and certificates stay as they were. A
    pupil who comes back in the same year gets that year's place reopened, since a pupil has
    one place a year. A current pupil without a place this year is simply placed."""
    locked = (
        await db.execute(
            select(Student)
            .where(Student.id == student.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    section = await db.get(Section, body.section_id)
    if section is None or section.school_id != locked.school_id:
        raise ValidationFailed("That section isn't in this school", code="people.section")
    year = await db.get(AcademicYear, section.year_id)
    assert year is not None
    require_open(year)
    same_year = (
        await db.execute(
            select(Enrolment).where(Enrolment.student_id == locked.id, Enrolment.year_id == year.id)
        )
    ).scalar_one_or_none()
    if same_year is not None and same_year.status == "active":
        raise Conflict("This pupil already has a place this year", code="people.already_placed")
    was = {
        "status": locked.status,
        "left_on": str(locked.left_on) if locked.left_on else None,
        "leaving_reason": locked.leaving_reason,
    }
    returning = locked.status != "enrolled"
    on = body.joined_on or max(school_today(), year.start_date)
    if returning and locked.left_on and on < locked.left_on:
        raise ValidationFailed(
            "The pupil can't come back before the day they left", code="people.readmit_date"
        )
    if same_year is not None:
        # Back in the same year: the year's one place opens again, in the chosen section.
        if not year.start_date <= on <= year.end_date:
            raise ValidationFailed(
                "The joining date must fall inside the year", code="people.enrolment_dates"
            )
        target, _ = await take_seat(db, section.id)
        same_year.section_history = [
            *same_year.section_history,
            {
                "left": str(same_year.left_on) if same_year.left_on else None,
                "back": str(on),
                "from": str(same_year.section_id),
                "to": str(target.id),
                "by": str(actor_id) if actor_id else None,
            },
        ]
        if same_year.section_id != target.id:
            same_year.roll_number = None
        same_year.section_id, same_year.class_id = target.id, target.class_id
        same_year.status, same_year.left_on = "active", None
        if same_year.result == "dropout":
            same_year.result = None
        if body.roll_number is not None:
            same_year.roll_number = body.roll_number
        same_year.updated_by = actor_id
        row = same_year
        await db.flush()
        await emit(db, "people.enrolment.changed", {"student_id": str(locked.id)})
    else:
        row = await enrol(db, locked, body, actor_id, new_to_school=returning)
    locked.status, locked.left_on, locked.leaving_reason = "enrolled", None, None
    locked.updated_by = actor_id
    await db.flush()
    await audit(
        db,
        "people.student.readmitted" if returning else "people.student.linked",
        target_type="student",
        target_id=locked.id,
        school_id=locked.school_id,
        changes={
            "before": was,
            "enrolment": enrolment_out(row),
            "same_year_place_reopened": same_year is not None,
            "source": source,
            "reason": reason,
        },
    )
    if returning:
        await emit(db, "people.student.readmitted", {"student_id": str(locked.id)})
    return row
