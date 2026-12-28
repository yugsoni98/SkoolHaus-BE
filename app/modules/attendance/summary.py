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

    def out(self, settings: AttendanceSettings) -> dict[str, Any]:
        pct = self.percent()
        need = settings.minimum_percent / 100 * self.teaching_days - self.present
        return {
            "teaching_days": self.teaching_days,
            "present_days": self.present,
            "absent_days": self.absent_days,
            "leave_days": self.leave_days,
            "late": self.late,
            "percent": pct,
            "minimum_percent": settings.minimum_percent,
            "below_minimum": pct < settings.minimum_percent,
            "days_short": max(0, int(-(-need // 1))) if pct < settings.minimum_percent else 0,
            "months": [
                {"month": m, "teaching_days": int(v[0]), "present_days": v[1]}
                for m, v in sorted(self.months.items())
            ],
        }


async def tallies(
    db: AsyncSession,
    year: AcademicYear,
    as_of: date,
    settings: AttendanceSettings,
    student_ids: list[uuid.UUID] | None = None,
) -> dict[uuid.UUID, Tally]:
    stmt = (
        select(AttendanceMark.student_id, AttendanceSession.on_date, AttendanceMark.mark)
        .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
        .where(AttendanceSession.year_id == year.id, AttendanceSession.on_date <= as_of)
    )
    if student_ids is not None:
        stmt = stmt.where(AttendanceMark.student_id.in_(student_ids))
    days: dict[uuid.UUID, dict[date, list[str]]] = defaultdict(lambda: defaultdict(list))
    for sid, on, mark in (await db.execute(stmt)).all():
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
