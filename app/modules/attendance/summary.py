"""How much school a pupil attended: teaching days, days present and the percentage the
board's minimum is checked against.

A day's value is the average of its registers for the pupil: present, on duty and (by
default) late count 1, half day 0.5, absent and leave 0. A teaching day is a day the pupil
was on a saved register. Leave is shown apart, since boards relax the minimum for it."""

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csvout import to_csv
from app.modules.academic.models import AcademicYear
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.attendance.settings import AttendanceSettings
from app.modules.people.directory import who
from app.modules.people.models import Enrolment


def score(mark: str, settings: AttendanceSettings) -> float:
    if mark in ("P", "OD"):
        return 1.0
    if mark == "L":
        return 1.0 if settings.late_counts_present else 0.5
    if mark == "H":
        return 0.5
    return 0.0


@dataclass
class Tally:
    teaching_days: int = 0
    present: float = 0.0
    leave_days: int = 0
    absent_days: int = 0
    late: int = 0
    months: dict[str, list[float]] = field(default_factory=lambda: defaultdict(lambda: [0, 0.0]))

    def percent(self) -> float:
        return round(100 * self.present / self.teaching_days, 1) if self.teaching_days else 100.0

    def days_short(self, minimum: int) -> int:
        """School days the pupil must attend in a row to reach the minimum. Each day
        attended adds a teaching day too, so the shortfall alone understates it: 60 of 100
        days against 75% needs 60, not 15. With a 100% minimum no number of days is enough
        once a day is missed, so the days missed are given."""
        tenths = round(self.present * 10)
        gap = minimum * self.teaching_days * 10 - 100 * tenths  # in thousandths of a day
        if gap <= 0:
            return 0
        if minimum >= 100:
            return int(-(-(self.teaching_days * 10 - tenths) // 10))
        return int(-(-gap // ((100 - minimum) * 10)))

    def out(self, settings: AttendanceSettings) -> dict[str, Any]:
        pct = self.percent()
        return {
            "teaching_days": self.teaching_days,
            "present_days": self.present,
            "absent_days": self.absent_days,
            "leave_days": self.leave_days,
            "late": self.late,
            "percent": pct,
            "minimum_percent": settings.minimum_percent,
            "below_minimum": pct < settings.minimum_percent,
            "days_short": (
                self.days_short(settings.minimum_percent) if pct < settings.minimum_percent else 0
            ),
            "months": [
                {"month": m, "teaching_days": int(v[0]), "present_days": v[1]}
                for m, v in sorted(self.months.items())
            ],
        }


async def off_days(
    db: AsyncSession,
    year: AcademicYear,
    registers: set[tuple[uuid.UUID, date]],
) -> dict[uuid.UUID, set[date]]:
    """Of the (section, day) pairs that have registers, the days the calendar as it stands
    now says each section is closed. A holiday declared after a register was taken still
    takes that day out of the summaries. Same rules as calendar.days, for the register
    days only, so a whole year's summary stays cheap."""
    from app.modules.academic import calendar
    from app.modules.academic.models import Section
    from app.modules.platform.models import School

    out: dict[uuid.UUID, set[date]] = {}
    if not registers:
        return out
    school = await db.get(School, year.school_id)
    if school is None:
        return out
    on_days = {d for _, d in registers}
    entries = await calendar.entries_between(db, year.id, min(on_days), max(on_days))
    classes = dict(
        (
            await db.execute(
                select(Section.id, Section.class_id).where(
                    Section.id.in_({sec for sec, _ in registers})
                )
            )
        ).all()
    )
    for sec, d in registers:
        target = calendar.Target(class_id=classes.get(sec), section_id=sec)
        working = year.start_date <= d <= year.end_date and calendar.week_rule(school, d)[0]
        todays = [
            e for e in entries if e.start_date <= d <= e.end_date and calendar.applies(e, target)
        ]
        if any(e.kind in calendar.OFF_KINDS for e in todays):
            working = False
        if any(e.kind == "working_day" for e in todays):
            working = True
        if not working:
            out.setdefault(sec, set()).add(d)
    return out


async def tallies(
    db: AsyncSession,
    year: AcademicYear,
    as_of: date,
    settings: AttendanceSettings,
    student_ids: list[uuid.UUID] | None = None,
) -> dict[uuid.UUID, Tally]:
    stmt = (
        select(
            AttendanceMark.student_id,
            AttendanceSession.on_date,
            AttendanceMark.mark,
            AttendanceSession.section_id,
        )
        .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
        .where(
            AttendanceSession.year_id == year.id,
            AttendanceSession.on_date <= as_of,
            AttendanceSession.voided_at.is_(None),
        )
    )
    if student_ids is not None:
        stmt = stmt.where(AttendanceMark.student_id.in_(student_ids))
    found = (await db.execute(stmt)).all()
    closed = await off_days(db, year, {(r[3], r[1]) for r in found})
    days: dict[uuid.UUID, dict[date, list[str]]] = defaultdict(lambda: defaultdict(list))
    for sid, on, mark, sec in found:
        if on in closed.get(sec, set()):
            continue
        days[sid][on].append(mark)
    out: dict[uuid.UUID, Tally] = {}
    for sid, per_day in days.items():
        t = Tally()
        for on, marks in per_day.items():
            value = sum(score(m, settings) for m in marks) / len(marks)
            t.teaching_days += 1
            t.present += value
            if all(m == "LV" for m in marks):
                t.leave_days += 1
            elif value == 0:
                t.absent_days += 1
            t.late += sum(1 for m in marks if m == "L")
            month = t.months[on.strftime("%Y-%m")]
            month[0] += 1
            month[1] += value
        t.present = round(t.present, 1)
        for v in t.months.values():
            v[1] = round(v[1], 1)
        out[sid] = t
    return out


async def shortage_csv(
    db: AsyncSession,
    year: AcademicYear,
    as_of: date,
    settings: AttendanceSettings,
    student_ids: list[uuid.UUID] | None = None,
) -> tuple[str, int]:
    found = await tallies(db, year, as_of, settings, student_ids)
    short = {k: v for k, v in found.items() if v.percent() < settings.minimum_percent}
    names = await who(db, set(short))
    rows = []
    for sid, t in sorted(short.items(), key=lambda kv: kv[1].percent()):
        n = names.get(sid, {})
        o = t.out(settings)
        rows.append(
            [
                n.get("name"),
                n.get("admission"),
                n.get("class"),
                o["teaching_days"],
                o["present_days"],
                o["leave_days"],
                o["absent_days"],
                o["percent"],
                o["days_short"],
            ]
        )
    header = [
        "Student",
        "Admission no.",
        "Class",
        "Teaching days",
        "Days present",
        "Days on leave",
        "Days absent",
        "Percent",
        "Days short",
    ]
    return to_csv(header, rows), len(short)


async def fill_udise_days(
    db: AsyncSession, year: AcademicYear, settings: AttendanceSettings, as_of: date
) -> int:
    """Writes whole days attended into each enrolment, which the UDISE export reads."""
    found = await tallies(db, year, as_of, settings)
    for sid, t in found.items():
        await db.execute(
            update(Enrolment)
            .where(Enrolment.student_id == sid, Enrolment.year_id == year.id)
            .values(days_attended=int(t.present))
        )
    return len(found)


async def month_grid(
    db: AsyncSession, section: Any, year_n: int, month: int, settings: AttendanceSettings
) -> tuple[list[str], list[list[Any]]]:
    """A section's month: one row per pupil on the roll that month, one column per day that
    has a register, then the month's totals."""
    import calendar
    from datetime import timedelta

    from app.modules.attendance.sheet import roster
    from app.modules.people.students import full_name

    first = date(year_n, month, 1)
    last = date(year_n, month, calendar.monthrange(year_n, month)[1])
    people: dict[uuid.UUID, tuple[Any, Any, Any]] = {}
    d = first
    while d <= last:
        for s, p, e in await roster(db, section, d):
            people.setdefault(s.id, (s, p, e))
        d += timedelta(days=7)
    for s, p, e in await roster(db, section, last):
        people.setdefault(s.id, (s, p, e))
    marks: dict[uuid.UUID, dict[date, list[str]]] = defaultdict(lambda: defaultdict(list))
    days: set[date] = set()

    for sid, on, mark in (
        await db.execute(
            select(AttendanceMark.student_id, AttendanceSession.on_date, AttendanceMark.mark)
            .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
            .where(
                AttendanceSession.section_id == section.id,
                AttendanceSession.on_date >= first,
                AttendanceSession.on_date <= last,
                AttendanceSession.voided_at.is_(None),
            )
        )
    ).all():
        marks[sid][on].append(mark)
        days.add(on)
    year = await db.get(AcademicYear, section.year_id)
    if year is not None and days:
        closed = (await off_days(db, year, {(section.id, d) for d in days})).get(section.id, set())
        days -= closed
        for per_day in marks.values():
            for d in closed:
                per_day.pop(d, None)
    cols = sorted(days)
    header = [
        "Roll no.",
        "Admission no.",
        "Student",
        *[str(c.day) for c in cols],
        "Days",
        "Present",
        "Percent",
    ]
    rows: list[list[Any]] = []

    def order(item: tuple[Any, Any, Any]) -> tuple[int, str]:
        return (item[2].roll_number or 999, item[1].first_name.lower())

    for s, p, e in sorted(people.values(), key=order):
        mine = marks.get(s.id, {})
        line: list[Any] = [e.roll_number, s.admission_number, full_name(p)]
        taught, present = 0, 0.0
        for c in cols:
            ms = mine.get(c)
            if not ms:
                line.append("")
                continue
            taught += 1
            value = sum(score(m, settings) for m in ms) / len(ms)
            present += value
            if settings.mode == "period" and len(ms) > 1:
                line.append(f"{sum(1 for m in ms if score(m, settings) >= 1)}/{len(ms)}")
            else:
                line.append(ms[0])
        line += [taught, round(present, 1), round(100 * present / taught, 1) if taught else ""]
        rows.append(line)
    return header, rows
