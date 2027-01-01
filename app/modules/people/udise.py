"""The UDISE+ student file: one row per student enrolled in a year, with the codes the UDISE+
student form uses, so the school copies it in rather than typing it again. Aadhaar goes in
only for someone allowed to read it."""

import csv
import io
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_field
from app.core.csvout import safe_cell
from app.modules.academic.models import AcademicYear, SchoolClass, Section, Stream
from app.modules.identity.models import Person
from app.modules.people import gov_ids
from app.modules.people.models import Enrolment, Guardian, Student, StudentGuardian
from app.modules.people.students import full_name
from app.modules.platform.models import School

GENDER = {"male": 1, "female": 2, "transgender": 3}
CATEGORY = {"general": 1, "sc": 2, "st": 3, "obc": 4}
MINORITY = {"muslim": 1, "christian": 2, "sikh": 3, "buddhist": 4, "parsi": 5, "jain": 6, "none": 7}
PREVIOUS = {"same_school": 1, "other_school": 2, "anganwadi": 3, "not_studying": 4}
RESULT = {
    "promoted": 1,
    "detained": 3,
    "promoted_without_exam": 4,
    "dropout": 5,
    "repeater_by_choice": 6,
}
STREAM_WORDS = (("arts", 1), ("hum", 1), ("sci", 2), ("pcm", 2), ("pcb", 2), ("com", 3), ("voc", 4))
COLUMNS = (
    "udise_code",
    "class",
    "section",
    "roll_number",
    "student_name",
    "gender",
    "date_of_birth",
    "mother_name",
    "father_name",
    "guardian_name",
    "aadhaar",
    "name_as_aadhaar",
    "mobile",
    "email",
    "mother_tongue",
    "social_category",
    "minority_group",
    "bpl",
    "aay",
    "ews",
    "cwsn",
    "impairment_type",
    "disability_certificate",
    "disability_percent",
    "indian_national",
    "out_of_school",
    "blood_group",
    "admission_number",
    "admission_date",
    "medium",
    "stream",
    "previous_year_status",
    "rte_12_1_c",
    "result",
    "marks_percent",
    "days_attended",
    "pen",
    "apaar_id",
)


def _yn(v: bool | None) -> int | str:
    return "" if v is None else (1 if v else 2)


def _stream(code: str | None) -> int | str:
    if not code:
        return ""
    low = code.lower()
    return next((n for w, n in STREAM_WORDS if low.startswith(w)), 5)


async def build(db: AsyncSession, year: AcademicYear, with_aadhaar: bool) -> tuple[bytes, int]:
    school = await db.get(School, year.school_id)
    assert school is not None
    rows = (
        await db.execute(
            select(Enrolment, Student, Person, SchoolClass, Section)
            .join(Student, Student.id == Enrolment.student_id)
            .join(Person, Person.id == Student.person_id)
            .join(SchoolClass, SchoolClass.id == Enrolment.class_id)
            .join(Section, Section.id == Enrolment.section_id)
            .where(Enrolment.year_id == year.id)
            .order_by(SchoolClass.position, Section.name, Enrolment.roll_number.nulls_last())
        )
    ).all()
    ids = [s.id for _, s, _, _, _ in rows]
    family: dict[uuid.UUID, dict[str, Any]] = {}
    for sg, g, p in (
        await db.execute(
            select(StudentGuardian, Guardian, Person)
            .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
            .join(Person, Person.id == Guardian.person_id)
            .where(StudentGuardian.student_id.in_(ids))
            .order_by(StudentGuardian.is_primary.desc())
        )
    ).all():
        f = family.setdefault(sg.student_id, {})
        f.setdefault(sg.relation, full_name(p))
        if g.phones:
            f.setdefault("mobile", g.phones[0].removeprefix("+91"))
        if g.email:
            f.setdefault("email", g.email)
    streams = {
        s.id: s.code
        for s in (
            await db.execute(select(Stream).where(Stream.school_id == year.school_id))
        ).scalars()
    }
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(COLUMNS)
    for e, s, p, c, sec in rows:
        f = family.get(s.id, {})
        aadhaar = decrypt_field(s.aadhaar_enc) if with_aadhaar and s.aadhaar_enc else ""
        w.writerow(
            [
                safe_cell(v)
                for v in [
                    school.udise_code or "",
                    c.grade_level,
                    sec.name,
                    e.roll_number or "",
                    full_name(p).upper(),
                    GENDER.get(p.gender or "", ""),
                    p.birth_date.strftime("%d/%m/%Y") if p.birth_date else "",
                    f.get("mother", ""),
                    f.get("father", ""),
                    f.get("guardian", ""),
                    aadhaar,
                    s.name_as_aadhaar or "",
                    f.get("mobile", ""),
                    f.get("email", ""),
                    s.mother_tongue or "",
                    CATEGORY.get(s.social_category or "", ""),
                    MINORITY.get(s.minority or "", ""),
                    _yn(s.bpl),
                    _yn(s.aay),
                    _yn(s.ews),
                    _yn(s.cwsn),
                    s.impairment_code or "",
                    _yn(s.disability_certificate),
                    s.disability_percent or "",
                    _yn(s.indian_national),
                    _yn(s.out_of_school),
                    s.blood_group or "",
                    s.admission_number,
                    s.admission_date.strftime("%d/%m/%Y"),
                    e.medium or "",
                    _stream(streams.get(e.stream_id)) if e.stream_id else "",
                    PREVIOUS.get(e.previous_status or "", ""),
                    _yn(e.rte),
                    RESULT.get(e.result or "", ""),
                    e.marks_percent if e.marks_percent is not None else "",
                    e.days_attended or "",
                    gov_ids.pen_of(s) or "",
                    gov_ids.apaar_of(s) or "",
                ]
            ]
        )
    return out.getvalue().encode("utf-8-sig"), len(rows)
