"""Student records and enrolments."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.crypto import clean_aadhaar, decrypt_field, encrypt_field, mask_aadhaar
from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.files.models import IdSequence
from app.core.files.sequences import format_number, next_number
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import (
    AcademicYear,
    ClassSubject,
    House,
    SchoolClass,
    Section,
    Stream,
    SubjectGroup,
)
from app.modules.academic.years import require_open
from app.modules.audit.writer import audit, diff, sensitive_names
from app.modules.identity.models import Person
from app.modules.people import gov_ids
from app.modules.people.models import ElectiveChoice, Enrolment, Student
from app.modules.people.schemas import (
    EnrolmentIn,
    EnrolmentPatch,
    StudentIn,
    StudentOut,
    StudentPatch,
)
from app.modules.people.settings import PeopleSettings
from app.modules.platform.lists import GRADE_ORDER
from app.modules.platform.models import School

PROFILE_FIELDS = (
    "mother_tongue",
    "social_category",
    "minority",
    "bpl",
    "aay",
    "ews",
    "cwsn",
    "impairment_code",
    "disability_percent",
    "disability_certificate",
    "blood_group",
    "indian_national",
    "out_of_school",
    "custom",
)


def search_text(person: Person, student: Student) -> str:
    parts = [
        person.first_name,
        person.middle_name,
        person.last_name,
        student.admission_number,
    ]  # PEN is encrypted, so a search by it goes through its index (gov_ids.pen_is)
    return " ".join(p for p in parts if p).lower()


def full_name(person: Person) -> str:
    return " ".join(p for p in (person.first_name, person.middle_name, person.last_name) if p)


async def _school(db: AsyncSession, school_id: uuid.UUID) -> School:
    school = await db.get(School, school_id)
    if school is None:
        raise NotFound(code="platform.school_not_found")
    return school


async def _start_single_series(db: AsyncSession, school: School) -> None:
    """A school that counted per year before carries on after its highest number."""
    highest = (
        await db.execute(
            select(func.max(IdSequence.next_value)).where(
                IdSequence.school_id == school.id,
                IdSequence.kind == "admission",
                IdSequence.year != 0,
            )
        )
    ).scalar_one()
    await db.execute(
        insert(IdSequence)
        .values(
            id=uuid7(),
            org_id=school.org_id,
            school_id=school.id,
            kind="admission",
            year=0,
            next_value=highest or 1,
        )
        .on_conflict_do_nothing(index_elements=["school_id", "kind", "year"])
    )


async def admission_number(
    db: AsyncSession, school: School, settings: PeopleSettings, on: date
) -> str:
    """The next free admission number. A pattern with {year} counts within the admission
    year; one without counts in a single series for the school, so numbers never repeat
    across years. A number already on record (typed by hand or brought in from a file) is
    skipped. The series row stays locked until the transaction ends, so two admissions at
    once can't take the same number."""
    pattern = settings.admission_number_pattern
    series = on.year if "{year" in pattern else 0
    if series == 0:
        await _start_single_series(db, school)
    for _ in range(10_000):
        seq = await next_number(db, school.org_id, school.id, "admission", series)
        number = format_number(pattern, short=school.code, year=on.year, seq=seq)
        taken = (
            await db.execute(
                select(Student.id).where(
                    Student.school_id == school.id, Student.admission_number == number
                )
            )
        ).first()
        if taken is None:
            return number
    raise Conflict(
        "No free admission number was found; type one in", code="people.admission_number_taken"
    )


def board_rules(
    board: str | None,
    grade: str,
    year: AcademicYear,
    joined_on: date,
    new_to_school: bool,
    body: EnrolmentIn,
) -> None:
    """CBSE: no direct admission to class 10 or 12, and class 9 and above after August 31
    needs the board's permission. Both can be recorded with a reason or a reference."""
    if board != "cbse":
        return
    order = GRADE_ORDER.get(grade, 0)
    if new_to_school and grade in ("10", "12") and not body.exception_reason:
        raise ValidationFailed(
            "CBSE doesn't allow direct admission to class 10 or 12. If the family moved or "
            "the board approved it, give the reason.",
            code="people.board_direct_admission",
        )
    late = date(year.start_date.year, 8, 31)
    if (
        new_to_school
        and order >= GRADE_ORDER["9"]
        and joined_on > late
        and not body.board_reference
    ):
        raise ValidationFailed(
            "Admission to class 9 and above after August 31 needs the board's permission. "
            "Give its reference.",
            code="people.board_late_admission",
        )


async def _check_section_extras(
    db: AsyncSession, section: Section, house_id: uuid.UUID | None, stream_id: uuid.UUID | None
) -> None:
    if house_id:
        house = await db.get(House, house_id)
        if house is None or house.school_id != section.school_id:
            raise ValidationFailed("That house isn't in this school", code="people.house")
    if stream_id:
        stream = await db.get(Stream, stream_id)
        if stream is None or stream.school_id != section.school_id:
            raise ValidationFailed("That stream isn't in this school", code="people.stream")


def closed_problem(section: Section, cls: SchoolClass) -> str | None:
    """Why a closed class or section takes no new pupils, or None when it is open."""
    if cls.status != "open":
        return f"{(cls.name or {}).get('en') or 'This class'} is closed to new pupils"
    if section.status != "open":
        return f"Section {section.name} is closed to new pupils"
    return None


async def take_seat(db: AsyncSession, section_id: uuid.UUID) -> tuple[Section, int]:
    """Lock the section while a pupil is placed in it, so two admissions at the same moment
    can't both take its last seat. Refuses a closed or full section; returns the section and
    how many pupils it had before this one."""
    section = (
        await db.execute(
            select(Section)
            .where(Section.id == section_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if section is None:
        raise ValidationFailed("That section isn't in this school", code="people.section")
    cls = await db.get(SchoolClass, section.class_id)
    assert cls is not None
    closed = closed_problem(section, cls)
    if closed:
        raise Conflict(closed, code="people.section_closed")
    count = (
        await db.execute(
            select(func.count())
            .select_from(Enrolment)
            .where(Enrolment.section_id == section.id, Enrolment.status == "active")
        )
    ).scalar_one()
    if count >= section.hard_limit:
        raise Conflict(
            f"Section {section.name} is full ({section.hard_limit} students)",
            code="people.section_full",
        )
    return section, count


async def enrol(
    db: AsyncSession,
    student: Student,
    body: EnrolmentIn,
    actor_id: uuid.UUID | None,
    new_to_school: bool,
) -> Enrolment:
    found = await db.get(Section, body.section_id)
    if found is None or found.school_id != student.school_id:
        raise ValidationFailed("That section isn't in this school", code="people.section")
    year = await db.get(AcademicYear, found.year_id)
    cls = await db.get(SchoolClass, found.class_id)
    assert year is not None
    assert cls is not None
    require_open(year)
    joined = body.joined_on or max(school_today(), year.start_date)
    if not year.start_date <= joined <= year.end_date:
        raise ValidationFailed(
            "The joining date must fall inside the year", code="people.enrolment_dates"
        )
    board_rules(cls.board or year.board, cls.grade_level, year, joined, new_to_school, body)
    await _check_section_extras(db, found, body.house_id, body.stream_id or found.stream_id)
    section, count = await take_seat(db, found.id)
    row = Enrolment(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        year_id=year.id,
        class_id=cls.id,
        section_id=section.id,
        roll_number=body.roll_number,
        house_id=body.house_id,
        stream_id=body.stream_id or section.stream_id,
        medium=body.medium or section.medium,
        rte=body.rte,
        previous_status=body.previous_status,
        joined_on=joined,
        board_reference=body.board_reference,
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "The student already has a place this year, or that roll number is taken",
            code="people.enrolment_exists",
        ) from exc
    await audit(
        db,
        "people.enrolment.created",
        target_type="student",
        target_id=student.id,
        changes={
            "section_id": str(section.id),
            "year_id": str(year.id),
            "rte": body.rte,
            "exception_reason": body.exception_reason,
            "board_reference": body.board_reference,
        },
    )
    await emit(
        db,
        "people.enrolment.created",
        {"student_id": str(student.id), "section_id": str(section.id)},
    )
    if count + 1 > section.normal_limit:
        row.section_history = [*row.section_history, {"note": "over_normal_limit"}]
    return row


async def create(
    db: AsyncSession,
    body: StudentIn,
    settings: PeopleSettings,
    actor_id: uuid.UUID | None,
    new_to_school: bool = True,
) -> tuple[Student, Enrolment | None]:
    school = await _school(db, body.school_id)
    if body.birth_date >= school_today():
        raise ValidationFailed("The date of birth must be in the past", code="people.birth_date")
    on = body.admission_date or school_today()
    person = Person(
        id=uuid7(),
        org_id=school.org_id,
        first_name=body.first_name.strip(),
        middle_name=body.middle_name,
        last_name=body.last_name,
        birth_date=body.birth_date,
        gender=body.gender,
        created_by=actor_id,
    )
    db.add(person)
    number = body.admission_number or await admission_number(db, school, settings, on)
    student = Student(
        id=uuid7(),
        org_id=school.org_id,
        school_id=school.id,
        person_id=person.id,
        admission_number=number,
        admission_date=on,
        created_by=actor_id,
    )
    for f in PROFILE_FIELDS:
        v = getattr(body, f)
        if v is not None:
            setattr(student, f, v)
    student.search_text = search_text(person, student)
    db.add(student)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "That admission number is taken", code="people.admission_number_taken"
        ) from exc
    enrolment = None
    if body.enrolment:
        enrolment = await enrol(db, student, body.enrolment, actor_id, new_to_school=new_to_school)
    await audit(
        db,
        "people.student.created",
        target_type="student",
        target_id=student.id,
        changes={"admission_number": number},
    )
    return student, enrolment


async def update(
    db: AsyncSession, student: Student, body: StudentPatch, actor_id: uuid.UUID | None
) -> Student:
    person = await db.get(Person, student.person_id)
    assert person is not None
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    if body.birth_date and body.birth_date != person.birth_date:
        current = await current_enrolment(db, student.id)
        if current is not None:
            cls = await db.get(SchoolClass, current.class_id)
            year = await db.get(AcademicYear, current.year_id)
            board = (cls.board if cls else None) or (year.board if year else None)
            if (
                board == "cbse"
                and cls
                and GRADE_ORDER.get(cls.grade_level, 0) >= GRADE_ORDER["9"]
                and not body.reason
            ):
                raise ValidationFailed(
                    "Changing the date of birth of a CBSE student in class 9 to 12 needs a "
                    "reason, because the board's records must match",
                    code="people.dob_reason",
                )
        before["birth_date"], after["birth_date"] = person.birth_date, body.birth_date
        person.birth_date = body.birth_date
    for f in ("first_name", "middle_name", "last_name", "gender"):
        v = getattr(body, f)
        if v is not None and v != getattr(person, f):
            before[f], after[f] = getattr(person, f), v
            setattr(person, f, v)
    for f in PROFILE_FIELDS:
        v = getattr(body, f)
        if v is not None and v != getattr(student, f):
            before[f], after[f] = getattr(student, f), v
            setattr(student, f, v)
    person.updated_by = student.updated_by = actor_id
    student.search_text = search_text(person, student)
    await db.flush()
    # Ordinary fields keep their old and new values; health, social category and the like
    # keep only that they changed, with keyed fingerprints.
    changes = diff(before, after, sensitive_names(StudentOut))
    if changes:
        await audit(
            db,
            "people.student.updated",
            target_type="student",
            target_id=student.id,
            school_id=student.school_id,
            changes={**changes, "reason": body.reason},
        )
    return student


def _old_aadhaar(student: Student) -> str | None:
    """The stored number, only to fingerprint it for the audit log."""
    if not student.aadhaar_enc:
        return None
    try:
        return decrypt_field(student.aadhaar_enc)
    except Exception:  # an unreadable old value still lets a new one be set
        return "unreadable"


def _old_id(student: Student, read: Any) -> str | None:
    """PEN or APAAR ID as stored, only to fingerprint it for the audit log."""
    try:
        value: str | None = read(student)
        return value
    except Exception:  # an unreadable old value still lets a new one be set
        return "unreadable"


async def _apaar_taken(db: AsyncSession, student: Student, apaar_id: str) -> bool:
    """Another pupil of the trust with this APAAR ID. The unique index catches the rest; this
    also finds one whose index was written under an older key."""
    other = await db.execute(
        select(Student.id).where(
            Student.org_id == student.org_id, gov_ids.apaar_is(apaar_id), Student.id != student.id
        )
    )
    return other.first() is not None


async def set_identity(
    db: AsyncSession,
    student: Student,
    aadhaar: str | None,
    clear: bool,
    name_as_aadhaar: str | None,
    pen: str | None,
    apaar_id: str | None,
) -> Student:
    changed = []
    old_aadhaar = new_aadhaar = _old_aadhaar(student)
    old_pen = new_pen = _old_id(student, gov_ids.pen_of)
    old_apaar = new_apaar = _old_id(student, gov_ids.apaar_of)
    before = {
        "aadhaar": old_aadhaar,
        "name_as_aadhaar": student.name_as_aadhaar,
        "pen": old_pen,
        "apaar_id": old_apaar,
    }
    if clear:
        student.aadhaar_enc = student.aadhaar_last4 = None
        new_aadhaar = None
        changed.append("aadhaar_removed")
    elif aadhaar is not None:
        try:
            digits = clean_aadhaar(aadhaar)
        except ValueError as exc:
            raise ValidationFailed(str(exc), code="people.aadhaar_invalid") from exc
        student.aadhaar_enc = encrypt_field(digits)
        student.aadhaar_last4 = digits[-4:]
        new_aadhaar = digits
        changed.append("aadhaar")
    if name_as_aadhaar is not None:
        student.name_as_aadhaar = name_as_aadhaar
        changed.append("name_as_aadhaar")
    if pen is not None:
        new_pen = gov_ids.clean(pen) or None
        gov_ids.set_pen(student, new_pen)
        changed.append("pen")
    if apaar_id is not None:
        new_apaar = gov_ids.clean(apaar_id) or None
        if new_apaar and await _apaar_taken(db, student, new_apaar):
            raise Conflict("Another student has that APAAR ID", code="people.apaar_taken")
        gov_ids.set_apaar(student, new_apaar)
        changed.append("apaar_id")
    after = {
        "aadhaar": new_aadhaar,
        "name_as_aadhaar": student.name_as_aadhaar,
        "pen": new_pen,
        "apaar_id": new_apaar,
    }
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict("Another student has that APAAR ID", code="people.apaar_taken") from exc
    person = await db.get(Person, student.person_id)
    assert person is not None
    student.search_text = search_text(person, student)
    await audit(
        db,
        "people.student.identity_changed",
        target_type="student",
        target_id=student.id,
        school_id=student.school_id,
        changes={"fields": changed, **diff(before, after, sensitive_names(StudentOut))},
    )
    return student


async def read_aadhaar(db: AsyncSession, student: Student, reason: str) -> str | None:
    await audit(
        db,
        "people.student.aadhaar_read",
        target_type="student",
        target_id=student.id,
        changes={"reason": reason},
        sensitive=frozenset({"identity"}),
    )
    return decrypt_field(student.aadhaar_enc) if student.aadhaar_enc else None


async def current_enrolment(db: AsyncSession, student_id: uuid.UUID) -> Enrolment | None:
    """The place that counts today: the active year's active enrolment first, then the
    latest active one, then the latest of any kind."""
    rows = (
        (
            await db.execute(
                select(Enrolment)
                .join(AcademicYear, AcademicYear.id == Enrolment.year_id)
                .where(Enrolment.student_id == student_id)
                .order_by(
                    (AcademicYear.status == "active").desc(),
                    (Enrolment.status == "active").desc(),
                    AcademicYear.start_date.desc(),
                )
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return None
    active = [r for r in rows if r.status == "active"]
    return (active or list(rows))[0]


async def change_enrolment(
    db: AsyncSession, row: Enrolment, body: EnrolmentPatch, actor_id: uuid.UUID | None
) -> Enrolment:
    year = await db.get(AcademicYear, row.year_id)
    assert year is not None
    require_open(year)
    changes: dict[str, Any] = {}
    if body.section_id and body.section_id != row.section_id:
        found = await db.get(Section, body.section_id)
        if found is None or found.year_id != row.year_id:
            raise ValidationFailed("Move to a section in the same year", code="people.section")
        target, _ = await take_seat(db, found.id)
        on = body.move_on or school_today()
        moves = [h for h in row.section_history if "to" in h and "on" in h]
        last = date.fromisoformat(str(moves[-1]["on"])) if moves else row.joined_on
        if on < last or on < year.start_date or on > year.end_date:
            raise ValidationFailed(
                "The move date is in the year, after the pupil joined and after any earlier move",
                code="people.move_date",
            )
        row.section_history = [
            *row.section_history,
            {
                "from": str(row.section_id),
                "to": str(target.id),
                "on": str(on),
                "by": str(actor_id) if actor_id else None,
            },
        ]
        changes["section"] = [str(row.section_id), str(target.id)]
        if target.class_id != row.class_id:  # electives belong to the old class's plan
            await db.execute(delete(ElectiveChoice).where(ElectiveChoice.enrolment_id == row.id))
        row.section_id, row.class_id, row.roll_number = target.id, target.class_id, None
    for f in (
        "roll_number",
        "house_id",
        "stream_id",
        "medium",
        "rte",
        "result",
        "marks_percent",
        "days_attended",
    ):
        v = getattr(body, f)
        if v is not None and v != getattr(row, f):
            changes[f] = str(v)
            setattr(row, f, v)
    if body.house_id or body.stream_id:
        section = await db.get(Section, row.section_id)
        assert section is not None
        await _check_section_extras(db, section, body.house_id, body.stream_id)
    row.updated_by = actor_id
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "That roll number is taken in this section", code="people.roll_taken"
        ) from exc
    if changes:
        await audit(
            db,
            "people.enrolment.updated",
            target_type="student",
            target_id=row.student_id,
            changes=changes,
        )
        await emit(db, "people.enrolment.changed", {"student_id": str(row.student_id)})
    return row


ORDERS = {
    "first_name": (Person.first_name, Person.last_name),
    "last_name": (Person.last_name, Person.first_name),
    "admission_number": (Student.admission_number,),
    "gender_name": (Person.gender, Person.first_name, Person.last_name),
}


async def number_section(db: AsyncSession, section: Section, order: str) -> int:
    rows = (
        (
            await db.execute(
                select(Enrolment)
                .join(Student, Student.id == Enrolment.student_id)
                .join(Person, Person.id == Student.person_id)
                .where(Enrolment.section_id == section.id, Enrolment.status == "active")
                .order_by(*ORDERS[order], Student.id)
            )
        )
        .scalars()
        .all()
    )
    for r in rows:
        r.roll_number = None
    await db.flush()
    for i, r in enumerate(rows, start=1):
        r.roll_number = i
    await db.flush()
    await audit(
        db,
        "people.roll_numbers.assigned",
        target_type="section",
        target_id=section.id,
        changes={"order": order, "count": len(rows)},
    )
    return len(rows)


async def set_electives(db: AsyncSession, row: Enrolment, line_ids: list[uuid.UUID]) -> None:
    lines = (
        (await db.execute(select(ClassSubject).where(ClassSubject.class_id == row.class_id)))
        .scalars()
        .all()
    )
    by_id = {ln.id: ln for ln in lines}
    chosen = []
    for lid in dict.fromkeys(line_ids):
        ln = by_id.get(lid)
        if ln is None or ln.requirement != "elective":
            raise ValidationFailed(
                "Pick electives from this class's plan", code="people.elective_not_in_plan"
            )
        if ln.section_ids and str(row.section_id) not in ln.section_ids:
            raise ValidationFailed(
                "That elective isn't offered in this section", code="people.elective_not_in_plan"
            )
        if ln.stream_ids and (row.stream_id is None or str(row.stream_id) not in ln.stream_ids):
            raise ValidationFailed(
                "That elective belongs to another stream", code="people.elective_stream"
            )
        chosen.append(ln)
    if chosen:
        groups = (
            (await db.execute(select(SubjectGroup).where(SubjectGroup.class_id == row.class_id)))
            .scalars()
            .all()
        )
        for g in groups:
            n = sum(1 for ln in chosen if ln.group_id == g.id)
            offered = [
                ln
                for ln in lines
                if ln.group_id == g.id
                and (not ln.stream_ids or (row.stream_id and str(row.stream_id) in ln.stream_ids))
            ]
            if offered and not g.min_choose <= n <= g.max_choose:
                raise ValidationFailed(
                    f"Choose {g.min_choose} to {g.max_choose} from {g.name.get('en', g.key)}",
                    code="people.elective_count",
                    details={"group": g.key, "chosen": n},
                )
    await db.execute(delete(ElectiveChoice).where(ElectiveChoice.enrolment_id == row.id))
    for ln in chosen:
        db.add(
            ElectiveChoice(
                id=uuid7(),
                org_id=row.org_id,
                school_id=row.school_id,
                enrolment_id=row.id,
                class_subject_id=ln.id,
            )
        )
    await db.flush()
    await audit(
        db,
        "people.electives.set",
        target_type="student",
        target_id=row.student_id,
        changes={"lines": [str(ln.id) for ln in chosen]},
    )


def enrolment_out(row: Enrolment) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "year_id": str(row.year_id),
        "class_id": str(row.class_id),
        "section_id": str(row.section_id),
        "roll_number": row.roll_number,
        "house_id": str(row.house_id) if row.house_id else None,
        "stream_id": str(row.stream_id) if row.stream_id else None,
        "medium": row.medium,
        "rte": row.rte,
        "status": row.status,
        "joined_on": row.joined_on.isoformat(),
        "left_on": row.left_on.isoformat() if row.left_on else None,
        "result": row.result,
        "section_history": row.section_history,
    }


def student_values(student: Student, person: Person, ids: bool = False) -> dict[str, Any]:
    """The record for StudentOut. PEN and APAAR ID are decrypted only with ids=True, for a
    reader allowed to see them (people.student.read_ids) or the family's own copy."""
    out = {
        c: getattr(student, c)
        for c in (
            "id",
            "school_id",
            "person_id",
            "admission_number",
            "admission_date",
            "status",
            "name_as_aadhaar",
            *PROFILE_FIELDS,
            "left_on",
            "leaving_reason",
        )
    }
    out.update(
        first_name=person.first_name,
        middle_name=person.middle_name,
        last_name=person.last_name,
        birth_date=person.birth_date,
        gender=person.gender,
        aadhaar=mask_aadhaar(student.aadhaar_last4),
        pen=gov_ids.pen_of(student) if ids else None,
        apaar_id=gov_ids.apaar_of(student) if ids else None,
    )
    return out
