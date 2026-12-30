"""Bring existing students and guardians in from a CSV: check every row first, then save all
rows or none. Dates may be 2014-05-10 or 10-05-2014 / 10/05/2014 (day first, as Indian
registers write them)."""

import csv
import io
import re
import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import ValidationFailed
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.audit.writer import audit
from app.modules.identity.models import Person
from app.modules.identity.normalise import normalise_phone
from app.modules.people import guardians
from app.modules.people.models import Student
from app.modules.people.schemas import EnrolmentIn, GuardianIn, LinkIn, StudentIn
from app.modules.people.settings import PeopleSettings
from app.modules.people.students import create

MAX_ROWS = 5000
REQUIRED = {"first_name", "birth_date", "gender", "class", "section"}
GENDERS = {
    "m": "male",
    "male": "male",
    "boy": "male",
    "f": "female",
    "female": "female",
    "girl": "female",
    "t": "transgender",
    "transgender": "transgender",
}
CATEGORIES = {"general": "general", "gen": "general", "sc": "sc", "st": "st", "obc": "obc"}
GUARDIANS = (
    ("father", "father_name", "father_phone"),
    ("mother", "mother_name", "mother_phone"),
    ("guardian", "guardian_name", "guardian_phone"),
)


ROMAN = {
    "i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6",
    "vii": "7", "viii": "8", "ix": "9", "x": "10", "xi": "11", "xii": "12",
}  # fmt: skip
WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12",
    "first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5", "sixth": "6",
    "seventh": "7", "eighth": "8", "ninth": "9", "tenth": "10", "eleventh": "11",
    "twelfth": "12",
}  # fmt: skip
PRE_PRIMARY = {
    "nursery": "pp1", "nur": "pp1", "balvatika1": "pp1", "bv1": "pp1", "kg1": "pp2",
    "lkg": "pp2", "lowerkg": "pp2", "balvatika2": "pp2", "bv2": "pp2", "kg2": "pp3",
    "ukg": "pp3", "upperkg": "pp3", "balvatika3": "pp3", "bv3": "pp3",
    "prenursery": "pp1", "playgroup": "pp1",
}  # fmt: skip
_LEAD = re.compile(r"^(class|grade|standard|std|kaksha|कक्षा)(?=\s|\d|$)")
_SPACES = re.compile(r"[\s\u00a0\u200b\u200c\u200d\ufeff._\-/]+")


def class_key(raw: str) -> str:
    """One spelling for a class as people write it: "6", "Class 6", "class-VI", "6th",
    "Std. 6", "Six", 6.0 from a spreadsheet, "LKG" and "Nursery" all become a grade code."""
    t = str(raw).strip().lower()
    if re.fullmatch(r"\d+\.0+", t):  # a whole number a spreadsheet saved as 6.0
        t = t.split(".")[0]
    t = _SPACES.sub(" ", t).strip()
    t = _LEAD.sub("", t).strip()
    t = re.sub(r"^(\d+)\s*(st|nd|rd|th)$", r"\1", t)
    compact = t.replace(" ", "")
    if compact in PRE_PRIMARY:
        return PRE_PRIMARY[compact]
    if compact in ROMAN:
        return ROMAN[compact]
    if compact in WORDS:
        return WORDS[compact]
    if compact.isdigit():
        return str(int(compact))
    return compact


def section_key(raw: str) -> str:
    t = _SPACES.sub(" ", str(raw)).strip()
    t = re.sub(r"^(section|sec)\b\.?", "", t, flags=re.IGNORECASE).strip()
    return t.upper()


def parse_date(raw: str) -> date:
    raw = raw.strip()
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", raw)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return date.fromisoformat(raw)


async def check(
    db: AsyncSession, year: AcademicYear, text: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if len(text) > 2_000_000:
        raise ValidationFailed(
            "The file is too large; send at most 2 MB", code="people.import_size"
        )
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff").strip()))
    fields = {f.strip().lower() for f in (reader.fieldnames or [])}
    if not fields >= REQUIRED:
        raise ValidationFailed(
            "The first line must name at least the columns " + ", ".join(sorted(REQUIRED)),
            code="people.import_header",
        )
    year_classes = list(
        (
            await db.execute(
                select(SchoolClass)
                .where(SchoolClass.year_id == year.id)
                .order_by(SchoolClass.position)
            )
        ).scalars()
    )
    # A class is found by its grade code or by any of its names ("Class 6", "कक्षा 6").
    classes: dict[str, SchoolClass] = {}
    for c in year_classes:
        for name in (c.name or {}).values():
            classes.setdefault(class_key(name), c)
    for c in year_classes:
        classes[class_key(c.grade_level)] = c
    names = ", ".join((c.name or {}).get("en") or c.grade_level for c in year_classes)
    sections = {
        (s.class_id, section_key(s.name)): s
        for s in (await db.execute(select(Section).where(Section.year_id == year.id))).scalars()
    }
    taken_numbers = set(
        (
            await db.execute(
                select(Student.admission_number).where(Student.school_id == year.school_id)
            )
        ).scalars()
    )
    existing = {
        (p.first_name.lower(), (p.last_name or "").lower(), p.birth_date)
        for p in (
            await db.execute(
                select(Person)
                .join(Student, Student.person_id == Person.id)
                .where(Student.school_id == year.school_id)
            )
        ).scalars()
    }
    good, errors = [], []
    seen_numbers: set[str] = set()
    seen_people: set[tuple[str, str, date]] = set()
    for line, raw in enumerate(reader, start=2):
        if line - 1 > MAX_ROWS:
            raise ValidationFailed(
                f"Send at most {MAX_ROWS} students at a time", code="people.import_rows"
            )
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        problems: list[str] = []
        try:
            birth = parse_date(row["birth_date"])
        except ValueError:
            problems.append("birth_date must look like 2014-05-10 or 10-05-2014")
            birth = None
        gender = GENDERS.get(row["gender"].lower())
        if gender is None:
            problems.append("gender must be M, F or T")
        raw_class, raw_section = row["class"], row["section"]
        if not raw_section and class_key(raw_class) not in classes:
            # "6A", "6-A" or "Class 6 A" in the class column, with no section column value
            m = re.fullmatch(r"(.*?\d|.*?[ivx]+|.*?kg)[\s\-/]*([A-Za-z])", raw_class.strip(), re.I)
            if m and class_key(m.group(1)) in classes:
                raw_class, raw_section = m.group(1), m.group(2)
        cls = classes.get(class_key(raw_class))
        section = sections.get((cls.id, section_key(raw_section))) if cls else None
        if not raw_class:
            problems.append("class is required")
        elif cls is None:
            problems.append(
                f"there is no class {row['class']} in {year.name}"
                + (f"; this year has {names}" if names else "; this year has no classes yet")
            )
        elif section is None:
            have = sorted(n for (cid, n) in sections if cid == cls.id)
            problems.append(
                f"class {row['class']} has no section {raw_section or '(blank)'}"
                + (f"; it has {', '.join(have)}" if have else "; it has no sections yet")
            )
        number = row.get("admission_number") or None
        if number and (number in taken_numbers or number in seen_numbers):
            problems.append(f"admission number {number} is already used")
        if number:
            seen_numbers.add(number)
        if not row["first_name"]:
            problems.append("first_name is required")
        key = (row["first_name"].lower(), row.get("last_name", "").lower(), birth)
        if birth and (key in existing or key in seen_people):
            problems.append("a student with this name and date of birth is already here")
        if birth:
            seen_people.add(key)  # type: ignore[arg-type]
        category = row.get("social_category", "").lower()
        if category and category not in CATEGORIES:
            problems.append("social_category must be General, SC, ST or OBC")
        people = []
        for relation, name_col, phone_col in GUARDIANS:
            name, phone = row.get(name_col, ""), row.get(phone_col, "")
            if not name:
                continue
            try:
                people.append(
                    {
                        "relation": relation,
                        "name": name,
                        "phone": normalise_phone(phone) if phone else None,
                    }
                )
            except ValidationFailed:
                problems.append(f"{phone_col} isn't a valid phone number")
        admitted = None
        if row.get("admission_date"):
            try:
                admitted = parse_date(row["admission_date"])
            except ValueError:
                problems.append("admission_date must look like 2024-04-01 or 01-04-2024")
        roll = row.get("roll_number") or None
        if roll and not roll.isdigit():
            problems.append("roll_number must be a number")
        if problems:
            errors.append({"line": line, "problems": problems})
            continue
        assert section is not None
        assert birth is not None
        good.append(
            {
                "line": line,
                "first_name": row["first_name"],
                "last_name": row.get("last_name") or None,
                "birth_date": birth,
                "gender": gender,
                "section_id": section.id,
                "admission_number": number,
                "admission_date": admitted,
                "roll_number": int(roll) if roll else None,
                "social_category": CATEGORIES.get(category) if category else None,
                "mother_tongue": row.get("mother_tongue") or None,
                "pen": row.get("pen") or None,
                "guardians": people,
            }
        )
    return good, errors


async def save(
    db: AsyncSession,
    year: AcademicYear,
    rows: list[dict[str, Any]],
    settings: PeopleSettings,
    actor_id: uuid.UUID | None,
) -> int:
    for r in rows:
        student, _ = await create(
            db,
            StudentIn(
                school_id=year.school_id,
                first_name=r["first_name"],
                last_name=r["last_name"],
                birth_date=r["birth_date"],
                gender=r["gender"],
                admission_date=r["admission_date"] or year.start_date,
                admission_number=r["admission_number"],
                social_category=r["social_category"],
                mother_tongue=r["mother_tongue"],
                enrolment=EnrolmentIn(
                    section_id=r["section_id"],
                    roll_number=r["roll_number"],
                    joined_on=max(
                        year.start_date, min(r["admission_date"] or year.start_date, year.end_date)
                    ),
                    previous_status="same_school",
                ),
            ),
            settings,
            actor_id,
            new_to_school=False,  # already the school's students, so board entry rules don't apply
        )
        if r["pen"]:
            student.pen = r["pen"]
        for i, g in enumerate(r["guardians"]):
            found = await guardians.find_by_phone(db, g["phone"]) if g["phone"] else []
            first, _, last = g["name"].partition(" ")
            guardian = (
                found[0]
                if found
                else await guardians.create(
                    db,
                    year.org_id,
                    GuardianIn(
                        first_name=first,
                        last_name=last or None,
                        phones=[g["phone"]] if g["phone"] else [],
                    ),
                    actor_id,
                )
            )
            await guardians.link(
                db, student, guardian, LinkIn(relation=g["relation"], is_primary=i == 0), actor_id
            )
    await audit(
        db,
        "people.import.saved",
        target_type="academic_year",
        target_id=year.id,
        changes={"students": len(rows)},
    )
    return len(rows)
