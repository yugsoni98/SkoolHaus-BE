"""Students leaving, transfer certificates and the end-of-year promotion."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.files.sequences import format_number, next_number
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import (
    AcademicYear,
    ClassSubject,
    PromotionMap,
    SchoolClass,
    Section,
    Subject,
)
from app.modules.academic.years import require_open
from app.modules.audit.writer import audit
from app.modules.identity.models import Person
from app.modules.people import gov_ids
from app.modules.people.models import (
    Enrolment,
    Guardian,
    Student,
    StudentGuardian,
    TransferCertificate,
)
from app.modules.people.schemas import TcIn
from app.modules.people.settings import PeopleSettings
from app.modules.people.students import full_name
from app.modules.platform.lists import GRADE_CODES
from app.modules.platform.models import School

_ONES = (
    "",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_ORD = {
    "one": "first",
    "two": "second",
    "three": "third",
    "five": "fifth",
    "eight": "eighth",
    "nine": "ninth",
    "twelve": "twelfth",
}
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        rest = n % 100
        return _ONES[n // 100] + " hundred" + (" and " + _words(rest) if rest else "")
    rest = n % 1000
    return _words(n // 1000) + " thousand" + (" " + _words(rest) if rest else "")


def _ordinal(n: int) -> str:
    w = _words(n)
    last = w.split("-")[-1]
    if last in _ORD:
        return w[: -len(last)] + _ORD[last]
    if last.endswith("y"):
        return w[:-1] + "ieth"
    return w + "th"


def date_in_words(d: date) -> str:
    """15 January 2014 -> Fifteenth January Two thousand fourteen."""
    return f"{_ordinal(d.day).capitalize()} {MONTHS[d.month - 1]} {_words(d.year).capitalize()}"


LeaveHook = Callable[[AsyncSession, Student, date, uuid.UUID | None], Awaitable[int]]
LEAVE_HOOKS: list[LeaveHook] = []
"""Run after a student leaves; fees uses it to void invoices due after their last day."""


async def leave(
    db: AsyncSession, student: Student, on: date, reason: str, kind: str, actor_id: uuid.UUID | None
) -> Student:
    if student.status != "enrolled":
        raise Conflict("This student has already left", code="people.already_left")
    if on < student.admission_date:
        raise ValidationFailed("They can't leave before they joined", code="people.leave_dates")
    student.status, student.left_on, student.leaving_reason = "left", on, reason
    rows = (
        await db.execute(
            select(Enrolment).where(
                Enrolment.student_id == student.id, Enrolment.status == "active"
            )
        )
    ).scalars()
    for e in rows:
        e.status, e.left_on = "left", on
        if kind == "dropout":
            e.result = "dropout"
    await db.flush()
    await audit(
        db,
        "people.student.left",
        target_type="student",
        target_id=student.id,
        changes={"on": str(on), "kind": kind, "reason": reason},
    )
    for hook in LEAVE_HOOKS:
        await hook(db, student, on, actor_id)
    await emit(db, "people.student.left", {"student_id": str(student.id)})
    return student


async def _tc_fields(db: AsyncSession, student: Student, body: TcIn) -> dict[str, Any]:
    person = await db.get(Person, student.person_id)
    assert person is not None
    parents: dict[str, str] = {}
    for rel, p in (
        await db.execute(
            select(StudentGuardian.relation, Person)
            .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
            .join(Person, Person.id == Guardian.person_id)
            .where(StudentGuardian.student_id == student.id)
        )
    ).all():
        parents.setdefault(rel, full_name(p))
    enrolments = (
        await db.execute(
            select(Enrolment, SchoolClass)
            .join(SchoolClass, SchoolClass.id == Enrolment.class_id)
            .where(Enrolment.student_id == student.id)
            .order_by(Enrolment.joined_on)
        )
    ).all()
    first_class = (enrolments[0][1].name or {}).get("en") if enrolments else None
    last_e, last_c = enrolments[-1] if enrolments else (None, None)
    subjects: list[str] = []
    if last_c is not None:
        subjects = [
            n.get("en", "")
            for n in (
                await db.execute(
                    select(Subject.name)
                    .join(ClassSubject, ClassSubject.subject_id == Subject.id)
                    .where(
                        ClassSubject.class_id == last_c.id, ClassSubject.requirement == "compulsory"
                    )
                )
            ).scalars()
        ]
    birth = person.birth_date
    return {
        "name": full_name(person),
        "mother_name": parents.get("mother"),
        "father_name": parents.get("father"),
        "guardian_name": parents.get("guardian"),
        "birth_date": birth.isoformat() if birth else None,
        "birth_date_in_words": date_in_words(birth) if birth else None,
        "nationality": "Indian" if student.indian_national else "Other",
        "social_category": student.social_category,
        "admission_number": student.admission_number,
        "first_admitted_on": student.admission_date.isoformat(),
        "first_admitted_class": first_class,
        "last_class": (last_c.name or {}).get("en") if last_c else None,
        "last_result": last_e.result if last_e else None,
        "subjects": subjects,
        "qualified_for_promotion": body.qualified_for_promotion,
        "days_attended": last_e.days_attended if last_e else None,
        "games_and_activities": body.games_and_activities,
        "conduct": body.conduct,
        "applied_on": (body.applied_on or school_today()).isoformat(),
        "left_on": student.left_on.isoformat() if student.left_on else None,
        "reason_for_leaving": body.reason_for_leaving or student.leaving_reason,
        "remarks": body.remarks,
        "pen": gov_ids.pen_of(student),
        "apaar_id": gov_ids.apaar_of(student),
    }


@dataclass
class Choices:
    """What staff decided for this promotion run."""

    detain: set[uuid.UUID] = field(default_factory=set)  # enrolment ids kept back by choice
    promote_anyway: set[uuid.UUID] = field(default_factory=set)  # failed, promoted by choice
    leaving_class_ids: set[uuid.UUID] = field(default_factory=set)  # this year's classes
    early_reason: str | None = None
    last_class: str | None = None  # the school's last class, from its settings


DuesCheck = Callable[[AsyncSession, Student], Awaitable[int | None]]
DUES_CHECKS: list[DuesCheck] = []
"""Each returns what the student still owes, or None where it has no say (fees off)."""


async def issue_tc(
    db: AsyncSession,
    student: Student,
    body: TcIn,
    settings: PeopleSettings,
    actor_id: uuid.UUID | None,
    reissue_of: uuid.UUID | None = None,
) -> TransferCertificate:
    if student.status == "enrolled":
        raise Conflict("Record the student's leaving first", code="people.tc_not_left")
    open_dues: int | None = None
    for check in DUES_CHECKS:
        found = await check(db, student)
        if found is not None:
            open_dues = (open_dues or 0) + found
    if reissue_of is not None:
        pass  # the first issue already passed the dues check
    elif open_dues is None:
        if not body.dues_cleared:
            raise ValidationFailed(
                "A TC is issued only after the school's dues are cleared", code="people.tc_dues"
            )
    elif open_dues > 0 and not body.dues_override_reason:
        raise Conflict(
            "This student has fees still due. Collect them, or give a reason to issue anyway.",
            code="people.tc_dues_open",
            details={"open_dues": open_dues},
        )
    live = (
        await db.execute(
            select(TransferCertificate.id).where(
                TransferCertificate.student_id == student.id,
                TransferCertificate.status == "issued",
                TransferCertificate.copy == 0,
            )
        )
    ).first()
    if live is not None:
        raise Conflict(
            "A TC is already issued; print a duplicate or cancel and reissue",
            code="people.tc_exists",
        )
    school = await db.get(School, student.school_id)
    assert school is not None
    today = school_today()
    seq = await next_number(db, student.org_id, student.school_id, "tc", today.year)
    serial = format_number(settings.tc_serial_pattern, short=school.code, year=today.year, seq=seq)
    row = TransferCertificate(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        serial_number=serial,
        issued_on=today,
        # PEN and APAAR ID are sealed in the certificate's copy as on the pupil's record.
        fields=gov_ids.seal_json(
            {
                **await _tc_fields(db, student, body),
                "all_dues_paid": "no" if open_dues else "yes",
            }
        ),
        dues_cleared_by=actor_id,
        reissue_of=reissue_of,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await audit(
        db,
        "people.tc.issued",
        target_type="student",
        target_id=student.id,
        changes={
            "serial": serial,
            "reissue_of": str(reissue_of) if reissue_of else None,
            "open_dues": open_dues,
            "dues_override_reason": body.dues_override_reason if open_dues else None,
        },
    )
    return row


async def get_tc(db: AsyncSession, tc_id: uuid.UUID) -> TransferCertificate:
    row = await db.get(TransferCertificate, tc_id)
    if row is None:
        raise NotFound(code="record.not_found")
    return row


async def duplicate(
    db: AsyncSession, tc: TransferCertificate, actor_id: uuid.UUID | None
) -> TransferCertificate:
    if tc.status != "issued" or tc.copy != 0:
        raise Conflict(
            "Duplicates are printed from the issued original", code="people.tc_not_original"
        )
    n = (
        await db.execute(
            select(func.max(TransferCertificate.copy)).where(
                TransferCertificate.school_id == tc.school_id,
                TransferCertificate.serial_number == tc.serial_number,
            )
        )
    ).scalar_one()
    row = TransferCertificate(
        id=uuid7(),
        org_id=tc.org_id,
        school_id=tc.school_id,
        student_id=tc.student_id,
        serial_number=tc.serial_number,
        copy=n + 1,
        issued_on=school_today(),
        fields=tc.fields,
        dues_cleared_by=tc.dues_cleared_by,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await audit(
        db,
        "people.tc.duplicate",
        target_type="student",
        target_id=tc.student_id,
        changes={"serial": tc.serial_number, "copy": row.copy},
    )
    return row


async def cancel(db: AsyncSession, tc: TransferCertificate, reason: str) -> None:
    if tc.status != "issued" or tc.copy != 0:
        raise Conflict("Only an issued original can be cancelled", code="people.tc_not_original")
    tc.status, tc.cancel_reason = "cancelled", reason
    await db.flush()
    await audit(
        db,
        "people.tc.cancelled",
        target_type="student",
        target_id=tc.student_id,
        changes={"serial": tc.serial_number, "reason": reason},
    )


def tc_out(t: TransferCertificate, ids: bool = False) -> dict[str, Any]:
    """The certificate; PEN and APAAR ID in full only with ids=True (people.student.read_ids),
    otherwise their last four digits."""
    return {
        "id": str(t.id),
        "serial_number": t.serial_number,
        "copy": t.copy,
        "duplicate": t.copy > 0,
        "issued_on": t.issued_on.isoformat(),
        "status": t.status,
        "fields": gov_ids.open_json(t.fields, full=ids),
        "reissue_of": str(t.reissue_of) if t.reissue_of else None,
        "cancel_reason": t.cancel_reason,
    }


# Promotion ----------------------------------------------------------------------------


def last_month_starts(year: AcademicYear) -> date:
    return year.end_date.replace(day=1)


async def _failed(db: AsyncSession, year: AcademicYear) -> set[uuid.UUID]:
    """Pupils whose latest published result this year is a fail. Empty when the exams
    module is off or nothing is published."""
    from app.core.modules.guard import module_on

    if not await module_on(db, year.school_id, "exams"):
        return set()
    from app.modules.exams.models import AssessmentPlan, ExamResult

    latest: dict[uuid.UUID, str] = {}
    rows = await db.execute(
        select(ExamResult.student_id, ExamResult.result)
        .join(AssessmentPlan, AssessmentPlan.id == ExamResult.plan_id)
        .where(
            AssessmentPlan.year_id == year.id,
            AssessmentPlan.published_at.is_not(None),
            ExamResult.published.is_(True),
        )
        .order_by(AssessmentPlan.published_at)
    )
    for sid, result in rows.all():
        latest[sid] = result  # the last published plan wins
    return {sid for sid, r in latest.items() if r == "fail"}


def _name(c: SchoolClass) -> str:
    return str((c.name or {}).get("en") or c.grade_level)


async def promote(
    db: AsyncSession,
    year: AcademicYear,
    to_year: AcademicYear | None,
    choices: Choices,
    dry_run: bool,
    actor_id: uuid.UUID | None,
) -> dict[str, Any]:
    """Move each pupil of the year into the next grade's class of the new year.

    - The next class is found by grade order in the new year. With none there (a school
      opening class 7 next year, a class added later, a map row gone) the pupils are
      unplaced: they stay in their class for staff to place, never passed out.
    - Pupils pass out only from the school's last class (class 12 unless the school's
      settings say another) or a class staff chose to leave.
    - A pupil whose latest published result is a fail is held back, unless staff promote
      them anyway; either way it is on record.
    - Before the year's last month a run needs a reason. An early run places pupils in the
      new year but keeps them in this year's class, so invoices, notices and counts still
      find them; a run from the last month on closes this year's places.

    With no new year yet (a dry run before the rollover), the preview uses this year's open
    classes and sections as the new year's, which is what the rollover will make."""
    if to_year is not None:
        if to_year.school_id != year.school_id or to_year.start_date <= year.start_date:
            raise ValidationFailed(
                "Promote into a later year of the same school", code="people.promote_year"
            )
        require_open(to_year)
    elif not dry_run:
        raise ValidationFailed(
            "Roll the year over first, so classes in the new year exist",
            code="people.promote_no_map",
        )
    today = school_today()
    runs_from = last_month_starts(year)
    early = today < runs_from and year.status != "closed"
    if early and not dry_run and not choices.early_reason:
        raise ValidationFailed(
            f"Promotion runs from {runs_from.isoformat()}, the year's last month. To run it "
            "now, give the reason.",
            code="people.promote_early",
            details={"runs_from": runs_from.isoformat()},
        )
    old_classes = {
        c.id: c
        for c in (
            await db.execute(select(SchoolClass).where(SchoolClass.year_id == year.id))
        ).scalars()
    }
    old_sections = {
        s.id: s
        for s in (await db.execute(select(Section).where(Section.year_id == year.id))).scalars()
    }
    if to_year is not None:
        new_classes = list(
            (
                await db.execute(select(SchoolClass).where(SchoolClass.year_id == to_year.id))
            ).scalars()
        )
        new_sections = list(
            (
                await db.execute(
                    select(Section)
                    .where(Section.year_id == to_year.id, Section.status == "open")
                    .order_by(Section.name)
                )
            ).scalars()
        )
        moves = {
            m.from_class_id: m
            for m in (
                await db.execute(
                    select(PromotionMap).where(
                        PromotionMap.from_year_id == year.id,
                        PromotionMap.to_year_id == to_year.id,
                    )
                )
            ).scalars()
        }
        filled: dict[uuid.UUID, int] = dict(
            (
                await db.execute(
                    select(Enrolment.section_id, func.count())
                    .where(Enrolment.year_id == to_year.id)
                    .group_by(Enrolment.section_id)
                )
            ).all()
        )
        placed_next: dict[uuid.UUID, Enrolment] = {
            e.student_id: e
            for e in (
                await db.execute(select(Enrolment).where(Enrolment.year_id == to_year.id))
            ).scalars()
        }
    else:  # the rollover's copy, previewed
        new_classes = [c for c in old_classes.values() if c.status == "open"]
        new_sections = sorted(
            (s for s in old_sections.values() if s.status == "open"), key=lambda s: s.name
        )
        moves, filled, placed_next = {}, {}, {}
    new_by_id = {c.id: c for c in new_classes}
    by_grade: dict[tuple[str, str | None], SchoolClass] = {}
    for c in sorted(new_classes, key=lambda c: c.position):
        by_grade.setdefault((c.grade_level, c.board), c)
        by_grade.setdefault((c.grade_level, None), c)
    sections: dict[uuid.UUID, list[Section]] = {}
    for sec in new_sections:
        sections.setdefault(sec.class_id, []).append(sec)
    last_grade = choices.last_class or GRADE_CODES[-1]

    def same_grade(c: SchoolClass) -> SchoolClass | None:
        return by_grade.get((c.grade_level, c.board)) or by_grade.get((c.grade_level, None))

    def next_class(c: SchoolClass) -> SchoolClass | None:
        m = moves.get(c.id)
        if m is not None and m.to_class_id in new_by_id:
            return new_by_id[m.to_class_id]
        idx = GRADE_CODES.index(c.grade_level)
        if idx + 1 >= len(GRADE_CODES):
            return None
        nxt = GRADE_CODES[idx + 1]
        return by_grade.get((nxt, c.board)) or by_grade.get((nxt, None))

    def leaves(c: SchoolClass) -> bool:
        return c.id in choices.leaving_class_ids or c.grade_level == last_grade

    failed = await _failed(db, year)
    current = list(
        (
            await db.execute(
                select(Enrolment).where(
                    Enrolment.year_id == year.id,
                    Enrolment.status.in_(("active", "promoted", "detained", "passed_out")),
                )
            )
        ).scalars()
    )
    people = {
        st.id: (st, p)
        for st, p in (
            await db.execute(
                select(Student, Person)
                .join(Person, Person.id == Student.person_id)
                .where(Student.id.in_([e.student_id for e in current]))
            )
        ).all()
    }
    counts = {
        "promoted": 0,
        "detained": 0,
        "held_back": 0,
        "passed_out": 0,
        "already_done": 0,
        "finished": 0,
        "unplaced": 0,
    }
    per_class: dict[uuid.UUID, dict[str, Any]] = {}
    for c in sorted(
        old_classes.values(), key=lambda c: (GRADE_CODES.index(c.grade_level), c.position)
    ):
        if c.status != "open" and not any(e.class_id == c.id for e in current):
            continue
        target = next_class(c)
        per_class[c.id] = {
            "from_class_id": str(c.id),
            "from": _name(c),
            "from_grade": c.grade_level,
            "to_class_id": str(target.id) if target and to_year is not None else None,
            "to": _name(target) if target else None,
            "leaves": leaves(c),
            "pupils": 0,
            "promoted": 0,
            "detained": 0,
            "passed_out": 0,
            "unplaced": 0,
        }
    unplaced: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    overrides: list[str] = []
    start = to_year.start_date if to_year else year.end_date

    def who(e: Enrolment) -> dict[str, Any]:
        st, p = people[e.student_id]
        return {
            "enrolment_id": str(e.id),
            "student_id": str(st.id),
            "name": full_name(p),
            "admission_number": st.admission_number,
            "class": _name(old_classes[e.class_id]),
        }

    for e in current:
        cls = old_classes[e.class_id]
        row = per_class.get(cls.id)
        if row is not None:
            row["pupils"] += 1
        done_next = placed_next.get(e.student_id)
        if done_next is not None or e.status != "active":
            if e.status == "active" and done_next is not None and not early:
                # Placed by an early run or by hand: this year's place closes now.
                counts["finished"] += 1
                if not dry_run:
                    moved_to = new_by_id.get(done_next.class_id)
                    kept_back = moved_to is not None and moved_to.grade_level == cls.grade_level
                    e.status = "detained" if kept_back else "promoted"
                    e.result = e.result or e.status
            else:
                counts["already_done"] += 1
            continue
        student = people[e.student_id][0]
        if student.status != "enrolled":
            counts["already_done"] += 1
            continue
        detain_by_choice = e.id in choices.detain
        fails = e.student_id in failed
        if fails and not detain_by_choice:
            if e.id in choices.promote_anyway:
                overrides.append(str(e.id))
            else:
                held.append(who(e))
        keep_back = detain_by_choice or (fails and e.id not in choices.promote_anyway)
        if keep_back:
            target, outcome = same_grade(cls), "detained"
        elif leaves(cls):
            target, outcome = None, "passed_out"
        else:
            target, outcome = next_class(cls), "promoted"
        if outcome == "passed_out":
            counts["passed_out"] += 1
            if row is not None:
                row["passed_out"] += 1
            if not dry_run and not early:  # an early run leaves them in school until the end
                e.status, e.result = "passed_out", e.result or "promoted"
                student.status, student.left_on = "passed_out", year.end_date
            continue
        if target is None:
            counts["unplaced"] += 1
            if row is not None:
                row["unplaced"] += 1
            unplaced.append(
                {
                    **who(e),
                    "why": "no class for the next grade in the new year"
                    if outcome == "promoted"
                    else "no class of this grade in the new year",
                }
            )
            continue
        name = old_sections[e.section_id].name if e.section_id in old_sections else None
        options = sorted(sections.get(target.id, []), key=lambda s: s.name != name)
        place = next((s for s in options if filled.get(s.id, 0) < s.hard_limit), None)
        if place is None:
            counts["unplaced"] += 1
            if row is not None:
                row["unplaced"] += 1
            unplaced.append({**who(e), "why": "every section is full"})
            continue
        filled[place.id] = filled.get(place.id, 0) + 1
        counts[outcome] += 1
        if row is not None:
            row[outcome] += 1
        if keep_back and fails and not detain_by_choice:
            counts["held_back"] += 1
        if dry_run or to_year is None:
            continue
        e.result = "detained" if outcome == "detained" else (e.result or "promoted")
        if not early:
            e.status = outcome
        db.add(
            Enrolment(
                id=uuid7(),
                org_id=e.org_id,
                school_id=e.school_id,
                student_id=e.student_id,
                year_id=to_year.id,
                class_id=target.id,
                section_id=place.id,
                house_id=e.house_id,
                stream_id=e.stream_id,
                medium=e.medium,
                rte=e.rte,
                previous_status="same_school",
                joined_on=start,
                created_by=actor_id,
            )
        )
    if not dry_run and to_year is not None:
        try:
            await db.flush()
        except IntegrityError as exc:
            raise Conflict(
                "Someone else is promoting this year", code="people.promote_busy"
            ) from exc
        await audit(
            db,
            "people.year.promoted",
            target_type="academic_year",
            target_id=year.id,
            changes={
                "to_year": str(to_year.id),
                **counts,
                "early": early,
                "early_reason": choices.early_reason if early else None,
                "detained_by_choice": sorted(str(x) for x in choices.detain),
                "held_back_for_results": [h["enrolment_id"] for h in held],
                "promoted_despite_fail": overrides,
                "leaving_classes": sorted(str(x) for x in choices.leaving_class_ids),
            },
        )
    return {
        "dry_run": dry_run,
        "to_year_id": str(to_year.id) if to_year else None,
        "early": early,
        "runs_from": runs_from.isoformat(),
        "counts": counts,
        "classes": list(per_class.values()),
        "held_back": held,
        "unplaced": unplaced,
    }


TC_LINES = (
    ("Name of the pupil", "name"),
    ("Mother's name", "mother_name"),
    ("Father's name", "father_name"),
    ("Guardian's name", "guardian_name"),
    ("Nationality", "nationality"),
    ("Social category", "social_category"),
    ("Date of birth", "birth_date"),
    ("Date of birth in words", "birth_date_in_words"),
    ("Admission number", "admission_number"),
    ("Date of first admission", "first_admitted_on"),
    ("Class at first admission", "first_admitted_class"),
    ("Class last studied", "last_class"),
    ("Result of the last exam", "last_result"),
    ("Subjects studied", "subjects"),
    ("Qualified for promotion", "qualified_for_promotion"),
    ("School days attended", "days_attended"),
    ("All dues paid", "all_dues_paid"),
    ("Games and activities", "games_and_activities"),
    ("General conduct", "conduct"),
    ("Date of application", "applied_on"),
    ("Date of leaving", "left_on"),
    ("Reason for leaving", "reason_for_leaving"),
    ("PEN", "pen"),
    ("APAAR ID", "apaar_id"),
    ("Remarks", "remarks"),
)


def _dmy(v: Any) -> Any:
    if isinstance(v, str) and len(v) == 10 and v[4] == "-" and v[7] == "-":
        return f"{v[8:]}/{v[5:7]}/{v[:4]}"
    return v


async def tc_pdf(db: AsyncSession, tc: TransferCertificate, ids: bool = True) -> bytes:
    """The certificate to print and sign. The signatures are the school's to add by hand.
    PEN and APAAR ID are printed in full only with ids=True, otherwise masked."""
    from app.core.pdf import text_pdf
    from app.modules.platform.logo import logo_image

    school = await db.get(School, tc.school_id)
    assert school is not None
    f = gov_ids.open_json(tc.fields, full=ids)
    lines: list[tuple[str, int, bool]] = [
        (str(school.name.get("en") or next(iter(school.name.values()), "")), 16, True),
        ("TRANSFER CERTIFICATE" + (f"  (DUPLICATE {tc.copy})" if tc.copy else ""), 13, True),
        (f"TC No. {tc.serial_number}     Issued on {_dmy(tc.issued_on.isoformat())}", 10, False),
        ("", 6, False),
    ]
    if tc.status == "cancelled":
        lines.append(("CANCELLED: " + (tc.cancel_reason or ""), 11, True))
    for n, (label, key) in enumerate(TC_LINES, start=1):
        v = f.get(key)
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v)
        if isinstance(v, str):
            v = _dmy(v.replace("_", " ") if key in ("qualified_for_promotion",) else v)
        lines.append((f"{n}. {label}: {v if v not in (None, '') else '-'}", 10, False))
    lines += [
        ("", 14, False),
        (
            "Prepared by ____________      Checked by ____________      Principal ____________",
            10,
            False,
        ),
    ]
    return text_pdf(lines, title=f"TC {tc.serial_number}", logo=await logo_image(db, school))
