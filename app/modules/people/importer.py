"""Bring existing students and guardians in from a CSV: check every row first, then save all
rows or none. Dates may be 2014-05-10 or 10-05-2014 / 10/05/2014 (day first, as Indian
registers write them).

A row whose admission number is already a pupil of the school updates that pupil, so the
student list can be downloaded, corrected and brought back. The check walks the same steps
as the save (seats, closed classes and sections, roll numbers, guardians), so a file the
check passes saves."""

import csv
import io
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.http.errors import ValidationFailed
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.academic.years import require_open
from app.modules.audit.writer import audit
from app.modules.identity.models import Person
from app.modules.identity.normalise import normalise_phone
from app.modules.people import gov_ids, guardians, leaving
from app.modules.people.models import Enrolment, Guardian, Student, StudentGuardian
from app.modules.people.schemas import (
    EnrolmentIn,
    EnrolmentPatch,
    GuardianIn,
    GuardianPatch,
    StudentIn,
    StudentPatch,
)
from app.modules.people.settings import PeopleSettings
from app.modules.people.students import (
    change_enrolment,
    closed_problem,
    create,
    enrol,
    update,
)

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
YES = {
    "yes": True, "y": True, "true": True, "1": True,
    "no": False, "n": False, "false": False, "0": False,
}  # fmt: skip
STATUSES = {"enrolled", "left", "passed_out"}
CORRECTED = "Corrected in the imported student file"
LEFT_REASON = "Marked as left in the imported student file"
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


EXCEL_EPOCH = date(1899, 12, 30)  # day 0 of Excel's date numbers (after its 1900 leap bug)


def parse_date(raw: str) -> date:
    """2014-05-10, 10-05-2014, 10/05/2014 or 10.05.2014; a date and time as a spreadsheet
    writes it (2014-05-10 00:00:00); or Excel's own date number (41769, or 41769.5 with a
    time), which is what a date cell holds when the sheet saves it as a plain number."""
    raw = raw.strip()
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", raw)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m = re.fullmatch(r"(\d{1,5})(\.\d+)?", raw)
    if m:
        serial = int(m.group(1))
        # 1 January 1920 to 31 December 2100: a date number, never a year or a day count
        if 7306 <= serial <= 73415:
            return EXCEL_EPOCH + timedelta(days=serial)
        raise ValueError("not a date")
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[T ]\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?", raw)
    if m:
        return date.fromisoformat(m.group(1))
    return date.fromisoformat(raw)


def _split(name: str) -> tuple[str, str | None]:
    first, _, last = name.strip().partition(" ")
    return first, last.strip() or None


async def check(
    db: AsyncSession, year: AcademicYear, text: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if len(text) > 2_000_000:
        raise ValidationFailed(
            "The file is too large; send at most 2 MB", code="people.import_size"
        )
    require_open(year)
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff").strip()))
    fields = {f.strip().lower() for f in (reader.fieldnames or []) if f}
    if not fields >= REQUIRED:
        raise ValidationFailed(
            "The first line must name at least the columns " + ", ".join(sorted(REQUIRED)),
            code="people.import_header",
        )
    sheet_rows = list(reader)
    if not any(
        any((v or "").strip() for v in r.values() if isinstance(v, str)) for r in sheet_rows
    ):
        raise ValidationFailed(
            "The sheet has its headings but no pupils under them", code="people.import_empty"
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
    all_sections = list(
        (await db.execute(select(Section).where(Section.year_id == year.id))).scalars()
    )
    sections = {(s.class_id, section_key(s.name)): s for s in all_sections}
    section_by_id = {s.id: s for s in all_sections}
    # Pupils of the school by admission number, with their place in this year if any.
    on_record: dict[str, tuple[Student, Person]] = {
        st.admission_number: (st, p)
        for st, p in (
            await db.execute(
                select(Student, Person)
                .join(Person, Person.id == Student.person_id)
                .where(Student.school_id == year.school_id)
            )
        ).all()
    }
    places: dict[Any, Enrolment] = {
        e.student_id: e
        for e in (await db.execute(select(Enrolment).where(Enrolment.year_id == year.id))).scalars()
    }
    existing = {
        (p.first_name.lower(), (p.last_name or "").lower(), p.birth_date)
        for st, p in on_record.values()
    }
    # Seats and roll numbers as the save will find them, row after row.
    seats: dict[Any, int] = {s.id: 0 for s in all_sections}
    rolls: dict[tuple[Any, int], Any] = {}
    for e in places.values():
        if e.status == "active":
            seats[e.section_id] = seats.get(e.section_id, 0) + 1
        if e.roll_number is not None:
            rolls[(e.section_id, e.roll_number)] = e.student_id
    good, errors = [], []
    seen_numbers: set[str] = set()
    seen_people: set[tuple[str, str, date]] = set()
    today = school_today()
    for line, raw in enumerate(sheet_rows, start=2):
        if line - 1 > MAX_ROWS:
            raise ValidationFailed(
                f"Send at most {MAX_ROWS} students at a time", code="people.import_rows"
            )
        # Cells beyond the named columns (DictReader files them under None) are left out.
        row = {
            k.strip().lower(): (v or "").strip() if isinstance(v, str) or v is None else ""
            for k, v in raw.items()
            if k is not None
        }
        problems: list[str] = []
        number = row.get("admission_number") or None
        found = on_record.get(number) if number else None
        mode = "update" if found else "add"
        student = found[0] if found else None
        place = places.get(student.id) if student else None
        try:
            birth = parse_date(row["birth_date"])
        except ValueError:
            problems.append("birth_date must look like 2014-05-10 or 10-05-2014")
            birth = None
        if birth and birth >= today:
            problems.append("birth_date must be in the past")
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
        if number and number in seen_numbers:
            problems.append(f"admission number {number} appears twice in the file")
        if number and len(number) > 40:
            problems.append("admission_number can be at most 40 characters")
        if number:
            seen_numbers.add(number)
        if not row["first_name"]:
            problems.append("first_name is required")
        for col, most in (("first_name", 100), ("last_name", 100), ("mother_tongue", 10)):
            if len(row.get(col, "")) > most:
                problems.append(f"{col} can be at most {most} characters")
        if len(row.get("pen", "")) > 20:
            problems.append("pen can be at most 20 characters")
        key = (row["first_name"].lower(), row.get("last_name", "").lower(), birth)
        if birth and ((mode == "add" and key in existing) or key in seen_people):
            problems.append("a student with this name and date of birth is already here")
        if birth:
            seen_people.add(key)  # type: ignore[arg-type]
        category = row.get("social_category", "").lower()
        if category and category not in CATEGORIES:
            problems.append("social_category must be General, SC, ST or OBC")
        rte_raw = row.get("rte", "").lower()
        if rte_raw and rte_raw not in YES:
            problems.append("rte must be yes or no")
        status = row.get("status", "").lower().replace(" ", "_")
        if status and status not in STATUSES:
            problems.append("status must be enrolled, left or passed_out")
        elif mode == "add" and status and status != "enrolled":
            problems.append("a new student must be enrolled; record leaving afterwards")
        elif student and status and status != student.status:
            if not (student.status == "enrolled" and status == "left"):
                problems.append(
                    f"status can only change from enrolled to left here; this student is "
                    f"{student.status.replace('_', ' ')}"
                )
            elif today < student.admission_date:
                problems.append("a student can't leave before the admission date")
        people = []
        for relation, name_col, phone_col in GUARDIANS:
            name, phone = row.get(name_col, ""), row.get(phone_col, "")
            if not name:
                continue
            first, last = _split(name)
            if len(first) > 100 or len(last or "") > 100:
                problems.append(f"{name_col} is too long")
            try:
                people.append(
                    {
                        "relation": relation,
                        "first_name": first,
                        "last_name": last,
                        "phone": normalise_phone(phone) if phone else None,
                        "phone_given": phone_col in row,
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
        roll_raw = row.get("roll_number", "")
        if roll_raw.endswith(".0") and roll_raw[:-2].isdigit():
            roll_raw = roll_raw[:-2]  # a spreadsheet's 3.0
        if roll_raw and not (roll_raw.isdigit() and 1 <= int(roll_raw) <= 999):
            problems.append("roll_number must be a number from 1 to 999")
        roll = int(roll_raw) if roll_raw.isdigit() and 1 <= int(roll_raw) <= 999 else None
        leaves = bool(student and status == "left" and student.status == "enrolled")
        if not problems and section is not None:
            # Where the pupil will sit after this row, exactly as the save moves them.
            sid = student.id if student else ("new", line)
            placed = mode == "add" or (student is not None and student.status == "enrolled")
            before = place.section_id if place else None
            after = section.id if placed and not leaves else before
            if leaves and place is not None and place.status == "active":
                seats[place.section_id] -= 1
            elif after is not None and after != before:
                assert cls is not None
                closed = closed_problem(section, cls)
                if closed:
                    problems.append(f"{closed} ({row['class']} {raw_section})")
                elif seats.get(after, 0) >= section.hard_limit:
                    problems.append(
                        f"section {section.name} of {row['class']} is full "
                        f"({section.hard_limit} students)"
                    )
                else:
                    if before is not None and place is not None and place.status == "active":
                        seats[before] -= 1
                    seats[after] = seats.get(after, 0) + 1
            if not problems and after is not None and not leaves:
                old_roll = place.roll_number if place else None
                new_roll = roll if roll is not None else (old_roll if after == before else None)
                holder = rolls.get((after, new_roll)) if new_roll else None
                if new_roll and holder is not None and holder != sid:
                    name_ = section_by_id[after].name
                    problems.append(f"roll number {new_roll} is taken in section {name_}")
                else:
                    if before is not None and old_roll is not None:
                        rolls.pop((before, old_roll), None)
                    if new_roll:
                        rolls[(after, new_roll)] = sid
        if problems:
            errors.append({"line": line, "problems": problems})
            continue
        assert section is not None
        assert birth is not None
        good.append(
            {
                "line": line,
                "mode": mode,
                "student_id": student.id if student else None,
                "first_name": row["first_name"],
                "last_name": row.get("last_name") or None,
                "birth_date": birth,
                "gender": gender,
                "section_id": section.id,
                "admission_number": number,
                "admission_date": admitted,
                "roll_number": roll,
                "social_category": CATEGORIES.get(category) if category else None,
                "mother_tongue": row.get("mother_tongue") or None,
                "pen": row.get("pen") or None,
                "rte": YES.get(rte_raw) if rte_raw else None,
                "leaves": leaves,
                "guardians": people,
            }
        )
    return good, errors


async def _add(
    db: AsyncSession,
    year: AcademicYear,
    r: dict[str, Any],
    settings: PeopleSettings,
    actor_id: uuid.UUID | None,
) -> Student:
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
                rte=bool(r["rte"]),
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
        gov_ids.set_pen(student, r["pen"])
    return student


async def _update(
    db: AsyncSession, year: AcademicYear, r: dict[str, Any], actor_id: uuid.UUID | None
) -> Student:
    student = await db.get(Student, r["student_id"])
    assert student is not None
    await update(
        db,
        student,
        StudentPatch(
            first_name=r["first_name"],
            last_name=r["last_name"],
            birth_date=r["birth_date"],
            gender=r["gender"],
            social_category=r["social_category"],
            mother_tongue=r["mother_tongue"],
            reason=CORRECTED,
        ),
        actor_id,
    )
    if r["pen"] and not gov_ids.same_pen(student, r["pen"]):
        gov_ids.set_pen(student, r["pen"])
    place = (
        await db.execute(
            select(Enrolment).where(
                Enrolment.student_id == student.id, Enrolment.year_id == year.id
            )
        )
    ).scalar_one_or_none()
    enrolled = student.status == "enrolled"
    if r["leaves"]:
        await leaving.leave(db, student, school_today(), LEFT_REASON, "left", actor_id)
    elif place is not None:
        moved = enrolled and place.section_id != r["section_id"]
        patch = EnrolmentPatch(
            section_id=r["section_id"] if moved else None,
            roll_number=r["roll_number"],
            rte=r["rte"],
        )
        if moved or patch.roll_number is not None or patch.rte is not None:
            await change_enrolment(db, place, patch, actor_id)
    elif enrolled:
        await enrol(
            db,
            student,
            EnrolmentIn(
                section_id=r["section_id"],
                roll_number=r["roll_number"],
                rte=bool(r["rte"]),
                joined_on=max(year.start_date, min(school_today(), year.end_date)),
                previous_status="same_school",
            ),
            actor_id,
            new_to_school=False,
        )
    return student


async def _family(
    db: AsyncSession, student: Student, people: list[dict[str, Any]], actor_id: uuid.UUID | None
) -> int:
    """Guardians as the row names them. One already linked in that relation is corrected in
    place (the same person, a fixed spelling or a new number); anyone else is matched or
    added. Returns how many "possible same family" flags were raised."""
    flags = 0
    for i, g in enumerate(people):
        current = (
            await db.execute(
                select(Guardian, Person)
                .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
                .join(Person, Person.id == Guardian.person_id)
                .where(
                    StudentGuardian.student_id == student.id,
                    StudentGuardian.relation == g["relation"],
                )
            )
        ).first()
        if current is not None:
            guardian, person = current
            patch = GuardianPatch()
            if guardians.name_key(person.first_name, person.last_name) != guardians.name_key(
                g["first_name"], g["last_name"]
            ):
                patch.first_name, patch.last_name = g["first_name"], g["last_name"] or ""
            if g["phone"] and g["phone"] not in guardian.phones[:1]:
                patch.phones = [g["phone"], *[p for p in guardian.phones[1:] if p != g["phone"]]][
                    :3
                ]
            if patch.first_name or patch.phones:
                await guardians.change(db, guardian, patch, actor_id)
            continue
        _, raised = await guardians.attach(
            db,
            student,
            GuardianIn(
                first_name=g["first_name"],
                last_name=g["last_name"],
                phones=[g["phone"]] if g["phone"] else [],
            ),
            g["relation"],
            i == 0,
            "import",
            actor_id,
        )
        flags += raised
    return flags


async def save(
    db: AsyncSession,
    year: AcademicYear,
    rows: list[dict[str, Any]],
    settings: PeopleSettings,
    actor_id: uuid.UUID | None,
    progress: Callable[[int], Awaitable[None]] | None = None,
) -> dict[str, int]:
    """Saves every row, reporting progress from 25% to 95% as it goes."""
    require_open(year)
    added = updated = flags = 0
    step = max(1, len(rows) // 20)
    for n, r in enumerate(rows, start=1):
        if progress is not None and n % step == 0:
            await progress(25 + 70 * n // len(rows))
        if r["mode"] == "update":
            student = await _update(db, year, r, actor_id)
            updated += 1
        else:
            student = await _add(db, year, r, settings, actor_id)
            added += 1
        flags += await _family(db, student, r["guardians"], actor_id)
    await audit(
        db,
        "people.import.saved",
        target_type="academic_year",
        target_id=year.id,
        changes={"students": len(rows), "added": added, "updated": updated, "flags": flags},
    )
    return {"saved": len(rows), "added": added, "updated": updated, "flags": flags}
