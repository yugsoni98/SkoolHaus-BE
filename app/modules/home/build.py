"""The first screen each app opens, in one answer. Each part comes from a module only where
the school has that module on, and each is fetched for all of a family's children at once,
so a parent of three costs the same number of queries as a parent of one."""

import uuid
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.academic.calendar import Target, applies
from app.modules.academic.models import AcademicYear, CalendarEntry, SchoolClass, Section
from app.modules.identity.models import Person
from app.modules.people.models import Enrolment, Student
from app.modules.people.students import full_name

DAYS_AHEAD = 7


async def modules_on(db: AsyncSession, schools: set[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    out: dict[uuid.UUID, set[str]] = defaultdict(set)
    if not schools:
        return out
    rows = await db.execute(
        text(
            "SELECT school_id, module_key FROM school_module WHERE enabled AND school_id = ANY(:s)"
        ),
        {"s": list(schools)},
    )
    for sid, key in rows.all():
        out[sid].add(key)
    return out


async def enrolments(
    db: AsyncSession, ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[Enrolment, AcademicYear, SchoolClass, Section]]:
    if not ids:
        return {}
    rows = await db.execute(
        select(Enrolment, AcademicYear, SchoolClass, Section)
        .join(AcademicYear, AcademicYear.id == Enrolment.year_id)
        .join(SchoolClass, SchoolClass.id == Enrolment.class_id)
        .join(Section, Section.id == Enrolment.section_id)
        .where(
            Enrolment.student_id.in_(ids),
            AcademicYear.status == "active",
            Enrolment.status == "active",
        )
    )
    return {e.student_id: (e, y, c, s) for e, y, c, s in rows.all()}


async def attendance(
    db: AsyncSession,
    registry: Any,
    org_id: uuid.UUID,
    kids: dict[uuid.UUID, tuple[Enrolment, AcademicYear, SchoolClass, Section]],
    today: date,
) -> dict[uuid.UUID, dict[str, Any]]:
    from app.modules.attendance import summary
    from app.modules.attendance.models import AttendanceMark, AttendanceSession
    from app.modules.attendance.settings import AttendanceSettings
    from app.modules.platform import settings_store

    out: dict[uuid.UUID, dict[str, Any]] = {}
    if not kids:
        return out
    marks: dict[uuid.UUID, list[str]] = defaultdict(list)
    for sid, mark in (
        await db.execute(
            select(AttendanceMark.student_id, AttendanceMark.mark)
            .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
            .where(
                AttendanceMark.student_id.in_(list(kids)),
                AttendanceSession.on_date == today,
                AttendanceSession.voided_at.is_(None),
            )
            .order_by(AttendanceSession.period)
        )
    ).all():
        marks[sid].append(mark)
    by_year: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for sid, (_, y, _, _) in kids.items():
        by_year[y.id].append(sid)
    for _, ids in by_year.items():
        y = kids[ids[0]][1]
        cfg: AttendanceSettings = await settings_store.read(
            db, registry, org_id, y.school_id, "attendance"
        )
        found = await summary.tallies(db, y, today, cfg, ids)
        for sid in ids:
            t = found.get(sid, summary.Tally())
            out[sid] = {
                "today": marks.get(sid) or None,
                "percent": t.percent(),
                "teaching_days": t.teaching_days,
                "below_minimum": t.percent() < cfg.minimum_percent,
            }
    return out


async def fees(
    db: AsyncSession, ids: list[uuid.UUID], today: date
) -> dict[uuid.UUID, dict[str, Any]]:
    from app.modules.fees.models import Invoice

    out: dict[uuid.UUID, dict[str, Any]] = {}
    rows = (
        (
            await db.execute(
                select(Invoice)
                .where(Invoice.student_id.in_(ids), Invoice.status.in_(("open", "part_paid")))
                .order_by(Invoice.due_on)
            )
        )
        .scalars()
        .all()
    )
    for sid in ids:
        mine = [i for i in rows if i.student_id == sid]
        nxt = next((i for i in mine if i.due_on >= today), None)
        out[sid] = {
            "overdue": sum(i.due for i in mine if i.due_on < today),
            "next_due": {"amount": nxt.due, "on": nxt.due_on.isoformat(), "label": nxt.label}
            if nxt
            else None,
            "open_total": sum(i.due for i in mine),
        }
    return out


async def unread_notices(db: AsyncSession, account_id: uuid.UUID) -> int:
    from app.modules.comms.models import Notice, NoticeReceipt

    n = await db.execute(
        select(func.count())
        .select_from(NoticeReceipt)
        .join(Notice, Notice.id == NoticeReceipt.notice_id)
        .where(
            NoticeReceipt.account_id == account_id,
            NoticeReceipt.read_at.is_(None),
            Notice.status == "published",
        )
    )
    return int(n.scalar_one())


async def upcoming(db: AsyncSession, years: set[uuid.UUID], today: date) -> list[CalendarEntry]:
    if not years:
        return []
    rows = await db.execute(
        select(CalendarEntry)
        .where(
            CalendarEntry.year_id.in_(years),
            CalendarEntry.start_date <= today + timedelta(days=DAYS_AHEAD),
            CalendarEntry.end_date >= today,
        )
        .order_by(CalendarEntry.start_date)
    )
    return list(rows.scalars())


def entry_out(e: CalendarEntry) -> dict[str, Any]:
    return {
        "kind": e.kind,
        "title": e.title,
        "from": e.start_date.isoformat(),
        "to": e.end_date.isoformat(),
    }


async def family_home(
    db: AsyncSession,
    registry: Any,
    org_id: uuid.UUID,
    account_id: uuid.UUID,
    students: list[tuple[Student, Person]],
    today: date,
) -> dict[str, Any]:
    ids = [s.id for s, _ in students]
    kids = await enrolments(db, ids)
    on = await modules_on(db, {s.school_id for s, _ in students})
    att_ids = {sid: k for sid, k in kids.items() if "attendance" in on[k[1].school_id]}
    att = await attendance(db, registry, org_id, att_ids, today)
    fee_ids = [s.id for s, _ in students if "fees" in on[s.school_id]]
    money = await fees(db, fee_ids, today) if fee_ids else {}
    cal = await upcoming(db, {k[1].id for k in kids.values()}, today)
    items = []
    for s, p in students:
        k = kids.get(s.id)
        entry: dict[str, Any] = {
            "student_id": str(s.id),
            "name": full_name(p),
            "school_id": str(s.school_id),
            "class": (k[3].display_name or {}).get("en") if k else None,
        }
        if s.id in att:
            entry["attendance"] = att[s.id]
        if s.id in money:
            entry["fees"] = money[s.id]
        if k:
            target = Target(class_id=k[2].id, section_id=k[3].id)
            entry["coming_up"] = [
                entry_out(e) for e in cal if e.year_id == k[1].id and applies(e, target)
            ]
        items.append(entry)
    any_comms = any("comms" in v for v in on.values())
    return {
        "date": today.isoformat(),
        "children": items,
        "unread_notices": await unread_notices(db, account_id) if any_comms else None,
    }


async def teacher_day(
    db: AsyncSession,
    registry: Any,
    org_id: uuid.UUID,
    account_id: uuid.UUID,
    today: date,
) -> dict[str, Any]:
    from app.modules.academic.models import Subject, TeachingAssignment

    rows = (
        await db.execute(
            select(TeachingAssignment, Section, AcademicYear)
            .join(Section, Section.id == TeachingAssignment.section_id)
            .join(AcademicYear, AcademicYear.id == TeachingAssignment.year_id)
            .where(
                TeachingAssignment.account_id == account_id,
                AcademicYear.status == "active",
                TeachingAssignment.valid_from <= today,
                (TeachingAssignment.valid_until.is_(None))
                | (TeachingAssignment.valid_until >= today),
            )
        )
    ).all()
    schools = {sec.school_id for _, sec, _ in rows}
    on = await modules_on(db, schools)
    subjects = {}
    sub_ids = {t.subject_id for t, _, _ in rows if t.subject_id}
    if sub_ids:
        subjects = {
            s.id: s
            for s in (await db.execute(select(Subject).where(Subject.id.in_(sub_ids)))).scalars()
        }
    taken: dict[uuid.UUID, int] = {}
    pending: dict[uuid.UUID, int] = {}
    sec_ids = [sec.id for _, sec, _ in rows if "attendance" in on[sec.school_id]]
    if sec_ids:
        from app.modules.attendance.models import AttendanceSession, LeaveRequest

        taken = dict(
            (
                await db.execute(
                    select(AttendanceSession.section_id, func.count())
                    .where(
                        AttendanceSession.section_id.in_(sec_ids),
                        AttendanceSession.on_date == today,
                        AttendanceSession.voided_at.is_(None),
                    )
                    .group_by(AttendanceSession.section_id)
                )
            ).all()
        )
        pending = dict(
            (
                await db.execute(
                    select(Enrolment.section_id, func.count())
                    .join(LeaveRequest, LeaveRequest.student_id == Enrolment.student_id)
                    .where(Enrolment.section_id.in_(sec_ids), LeaveRequest.status == "pending")
                    .group_by(Enrolment.section_id)
                )
            ).all()
        )
    out = []
    seen: set[uuid.UUID] = set()
    for t, sec, _ in rows:
        item: dict[str, Any] = {
            "section_id": str(sec.id),
            "section": (sec.display_name or {}).get("en"),
            "role": t.kind,
            "subject": subjects[t.subject_id].code if t.subject_id in subjects else None,
        }
        if "attendance" in on[sec.school_id] and t.kind == "class_teacher" and sec.id not in seen:
            item["register_taken_today"] = taken.get(sec.id, 0) > 0
            item["leave_waiting"] = pending.get(sec.id, 0)
            seen.add(sec.id)
        out.append(item)
    cal = await upcoming(db, {y.id for _, _, y in rows}, today)
    any_comms = any("comms" in v for v in on.values())
    years = {y.id: y for _, _, y in rows}
    periods = await periods_today(db, account_id, list(years.values()), on, today)
    return {
        "date": today.isoformat(),
        "classes": out,
        "periods_today": periods,
        "registers_to_take": sum(1 for x in out if x.get("register_taken_today") is False),
        "leave_waiting": sum(x.get("leave_waiting", 0) for x in out),
        "today": [entry_out(e) for e in cal if e.start_date <= today <= e.end_date],
        "unread_notices": await unread_notices(db, account_id) if any_comms else None,
    }


async def periods_today(
    db: AsyncSession,
    account_id: uuid.UUID,
    years: list[AcademicYear],
    on: dict[uuid.UUID, set[str]],
    today: date,
) -> list[dict[str, Any]] | None:
    """Today's periods from the published timetable, with substitutions this teacher covers
    and those someone else covers for them."""
    from app.modules.academic.models import Subject
    from app.modules.timetable.models import Substitution, Timetable, TimetableSlot

    ids = [y.id for y in years if "timetable" in on[y.school_id]]
    if not ids:
        return None
    tts = list(
        (
            await db.execute(
                select(Timetable.id).where(
                    Timetable.year_id.in_(ids), Timetable.status == "published"
                )
            )
        ).scalars()
    )
    if not tts:
        return None
    rows = (
        await db.execute(
            select(TimetableSlot, Subject, Section)
            .join(Subject, Subject.id == TimetableSlot.subject_id)
            .join(Section, Section.id == TimetableSlot.section_id)
            .where(
                TimetableSlot.timetable_id.in_(tts),
                TimetableSlot.teacher_id == account_id,
                TimetableSlot.day == today.weekday(),
            )
        )
    ).all()
    subs = (
        await db.execute(
            select(Substitution, Section)
            .join(Section, Section.id == Substitution.section_id)
            .where(
                Substitution.on_date == today,
                (Substitution.substitute_id == account_id)
                | (Substitution.absent_teacher_id == account_id),
            )
        )
    ).all()
    away = {(s.section_id, s.period) for s, _ in subs if s.absent_teacher_id == account_id}
    out: list[dict[str, Any]] = [
        {
            "period": slot.period,
            "section": (sec.display_name or {}).get("en"),
            "subject": sub.code,
            "covered_by_someone_else": (slot.section_id, slot.period) in away,
        }
        for slot, sub, sec in rows
    ]
    out += [
        {
            "period": s.period,
            "section": (sec.display_name or {}).get("en"),
            "subject": None,
            "substitution": True,
        }
        for s, sec in subs
        if s.substitute_id == account_id
    ]
    return sorted(out, key=lambda x: int(x["period"]))
