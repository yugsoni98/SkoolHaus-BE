"""The student list as a spreadsheet, in the same columns the import takes, so a school can
download, correct and bring back. Phones and social category appear only for staff who may
see them."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.access.actor import Actor
from app.modules.identity.models import Person
from app.modules.people import visibility
from app.modules.people.models import Enrolment, Guardian, Student, StudentGuardian

BASE = [
    "admission_number",
    "first_name",
    "last_name",
    "birth_date",
    "gender",
    "class",
    "section",
    "roll_number",
    "rte",
    "status",
]
FAMILY = ("father", "mother", "guardian")
GENDER = {"male": "M", "female": "F", "transgender": "T"}


async def students_table(
    db: AsyncSession,
    actor: Actor,
    year: AcademicYear,
    section_id: uuid.UUID | None,
    with_social: bool,
    with_family: bool,
    with_phones: bool,
) -> tuple[list[str], list[list[Any]]]:
    stmt = (
        select(Student, Person, Enrolment)
        .join(Person, Person.id == Student.person_id)
        .join(Enrolment, Enrolment.student_id == Student.id)
        .where(Enrolment.year_id == year.id, visibility.condition(actor, "people.student.read"))
    )
    if section_id:
        stmt = stmt.where(Enrolment.section_id == section_id)
    rows = (await db.execute(stmt)).all()
    classes = {
        c.id: c
        for c in (
            await db.execute(select(SchoolClass).where(SchoolClass.year_id == year.id))
        ).scalars()
    }
    sections = {
        s.id: s
        for s in (await db.execute(select(Section).where(Section.year_id == year.id))).scalars()
    }
    family: dict[uuid.UUID, dict[str, tuple[str, str]]] = {}
    if with_family and rows:
        links = await db.execute(
            select(StudentGuardian, Guardian, Person)
            .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
            .join(Person, Person.id == Guardian.person_id)
            .where(StudentGuardian.student_id.in_([s.id for s, _, _ in rows]))
        )
        for link, g, p in links.all():
            rel = link.relation if link.relation in FAMILY else "guardian"
            name = " ".join(x for x in (p.first_name, p.last_name) if x)
            phone = (g.phones or [""])[0] if with_phones else ""
            family.setdefault(link.student_id, {}).setdefault(rel, (name, phone))
    header = list(BASE)
    if with_social:
        header.append("social_category")
    if with_family:
        for rel in FAMILY:
            header.append(f"{rel}_name")
            if with_phones:
                header.append(f"{rel}_phone")
    out = []

    def order(r: tuple[Student, Person, Enrolment]) -> tuple[str, str, int, str]:
        _s, p, e = r
        c = classes.get(e.class_id)
        sec = sections.get(e.section_id)
        return (
            c.grade_level.zfill(3) if c else "",
            sec.name if sec else "",
            e.roll_number or 999,
            p.first_name.lower(),
        )

    for s, p, e in sorted(rows, key=order):
        c, sec = classes.get(e.class_id), sections.get(e.section_id)
        row: list[Any] = [
            s.admission_number,
            p.first_name,
            p.last_name or "",
            p.birth_date.strftime("%d/%m/%Y") if p.birth_date else "",
            GENDER.get(p.gender or "", p.gender or ""),
            c.grade_level if c else "",
            sec.name if sec else "",
            e.roll_number,
            "yes" if e.rte else "",
            s.status,
        ]
        if with_social:
            row.append(
                (s.social_category or "").upper() if s.social_category != "general" else "General"
            )
        if with_family:
            mine = family.get(s.id, {})
            for rel in FAMILY:
                name, phone = mine.get(rel, ("", ""))
                row.append(name)
                if with_phones:
                    row.append(phone)
        out.append(row)
    return header, out


def template() -> tuple[list[str], list[list[Any]]]:
    header = [
        "first_name",
        "last_name",
        "birth_date",
        "gender",
        "class",
        "section",
        "admission_number",
        "roll_number",
        "social_category",
        "father_name",
        "father_phone",
        "mother_name",
        "mother_phone",
    ]
    return header, [
        [
            "Aarav",
            "Sharma",
            "10/05/2014",
            "M",
            "6",
            "A",
            "",
            1,
            "General",
            "Rakesh Sharma",
            "9829041111",
            "Sunita Sharma",
            "9829042222",
        ]
    ]
