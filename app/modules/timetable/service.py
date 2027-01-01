"""Bell schedules, slots with clash checks, publishing and substitutions."""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import AcademicYear, Section, Subject, TeachingAssignment
from app.modules.audit.writer import audit
from app.modules.timetable.models import (
    BellSchedule,
    Room,
    Substitution,
    Timetable,
    TimetableSlot,
)
from app.modules.timetable.settings import TimetableSettings


def check_bells(days: list[int], periods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not days or any(d not in range(7) for d in days) or len(set(days)) != len(days):
        raise ValidationFailed(
            "Days run 0 (Monday) to 6 (Sunday), each once", code="timetable.days"
        )
    out = []
    last: time | None = None
    seen: set[int] = set()
    for p in periods:
        try:
            start, end = time.fromisoformat(p["start"]), time.fromisoformat(p["end"])
        except (KeyError, ValueError):
            raise ValidationFailed(
                "Each period needs a start and end like 08:00", code="timetable.times"
            ) from None
        if end <= start or (last and start < last):
            raise ValidationFailed(
                "Periods and breaks run in order without overlap", code="timetable.times"
            )
        last = end
        if p.get("break"):
            out.append({"break": str(p["break"])[:40], "start": p["start"], "end": p["end"]})
            continue
        n = int(p.get("n", 0))
        if n < 1 or n > 16 or n in seen:
            raise ValidationFailed("Number periods from 1, each once", code="timetable.numbers")
        seen.add(n)
        out.append({"n": n, "start": p["start"], "end": p["end"]})
    if not seen:
        raise ValidationFailed("Give at least one period", code="timetable.numbers")
    return out


def check_half_day(
    days: list[int], full: list[dict[str, Any]], half_days: list[int], half: list[dict[str, Any]]
) -> tuple[list[int], list[dict[str, Any]]]:
    """A shorter day, such as a Saturday half day: which days, and their own bell times.
    Its periods are some of the full day's, so registers and reports line up."""
    if not half_days and not half:
        return [], []
    if not half_days or not half:
        raise ValidationFailed(
            "A half day needs its days and its periods", code="timetable.half_day"
        )
    if any(d not in days for d in half_days):
        raise ValidationFailed(
            "Half days must be days the schedule runs", code="timetable.half_day"
        )
    periods = check_bells(half_days, half)
    numbers = {int(p["n"]) for p in full if "n" in p}
    if any(int(p["n"]) not in numbers for p in periods if "n" in p):
        raise ValidationFailed(
            "A half day's periods are some of the full day's periods", code="timetable.half_day"
        )
    return sorted(set(half_days)), periods


def day_periods(b: BellSchedule, day: int) -> list[dict[str, Any]]:
    """The bell times a day runs on: the shorter list on a half day, else the full one."""
    if day in (b.half_days or []) and b.half_day_periods:
        return list(b.half_day_periods)
    return list(b.periods)


def period_numbers(b: BellSchedule, day: int | None = None) -> list[int]:
    """The periods of the schedule, or of one day of it."""
    periods = b.periods if day is None else day_periods(b, day)
    return [int(p["n"]) for p in periods if "n" in p]


def period_times(b: BellSchedule, day: int) -> dict[int, tuple[time, time]]:
    return {
        int(p["n"]): (time.fromisoformat(p["start"]), time.fromisoformat(p["end"]))
        for p in day_periods(b, day)
        if "n" in p
    }


@dataclass(frozen=True)
class Clash:
    kind: str
    detail: dict[str, Any]


async def clashes(
    db: AsyncSession,
    tt: Timetable,
    section_id: uuid.UUID,
    day: int,
    period: int,
    subject_id: uuid.UUID,
    group_id: uuid.UUID | None,
    teacher_id: uuid.UUID | None,
    room_id: uuid.UUID | None,
    ignore: uuid.UUID | None = None,
) -> list[Clash]:
    rows = (
        (
            await db.execute(
                select(TimetableSlot).where(
                    TimetableSlot.timetable_id == tt.id,
                    TimetableSlot.day == day,
                    TimetableSlot.period == period,
                )
            )
        )
        .scalars()
        .all()
    )
    out = []
    for s in rows:
        if s.id == ignore or (s.section_id == section_id and s.subject_id == subject_id):
            continue
        if s.section_id == section_id and not (group_id and s.group_id == group_id):
            out.append(Clash("section_busy", {"subject_id": str(s.subject_id)}))
        if teacher_id and s.teacher_id == teacher_id:
            out.append(Clash("teacher_busy", {"section_id": str(s.section_id)}))
        if room_id and s.room_id == room_id:
            out.append(Clash("room_busy", {"section_id": str(s.section_id)}))
    return out


async def put_slot(
    db: AsyncSession,
    tt: Timetable,
    section: Section,
    day: int,
    period: int,
    subject_id: uuid.UUID,
    teacher_id: uuid.UUID | None,
    room_id: uuid.UUID | None,
    locked: bool,
    settings: TimetableSettings,
    actor_id: uuid.UUID | None,
) -> TimetableSlot:
    if tt.status != "draft":
        raise Conflict(
            "Only a draft changes; the published timetable changes by publishing a draft",
            code="timetable.not_draft",
        )
    bells = await db.get(BellSchedule, tt.bell_schedule_id)
    assert bells is not None
    if day not in bells.days or period not in period_numbers(bells, day):
        raise ValidationFailed(
            "That day or period isn't in the bell schedule", code="timetable.no_such_period"
        )
    if section.year_id != tt.year_id:
        raise NotFound(code="record.not_found")
    from app.modules.academic.models import ClassSubject

    cs = (
        await db.execute(
            select(ClassSubject).where(
                ClassSubject.class_id == section.class_id, ClassSubject.subject_id == subject_id
            )
        )
    ).scalar_one_or_none()
    if cs is None:
        raise ValidationFailed(
            "That subject isn't taught in this class", code="timetable.subject_not_in_class"
        )
    if room_id is not None:
        room = await db.get(Room, room_id)
        if room is None or room.school_id != tt.school_id:
            raise NotFound(code="record.not_found")
        if not room.active:
            raise ValidationFailed("That room is out of use", code="timetable.room_inactive")
    found = await clashes(
        db, tt, section.id, day, period, subject_id, cs.group_id, teacher_id, room_id
    )
    if found:
        raise Conflict(
            "That period is already taken",
            code="timetable.clash",
            details={"clashes": [{"kind": c.kind, **c.detail} for c in found]},
        )
    if teacher_id:
        load = (
            await db.execute(
                select(func.count()).where(
                    TimetableSlot.timetable_id == tt.id,
                    TimetableSlot.teacher_id == teacher_id,
                    TimetableSlot.day == day,
                    (TimetableSlot.section_id != section.id) | (TimetableSlot.period != period),
                )
            )
        ).scalar_one()
        if load >= settings.max_periods_per_day:
            raise Conflict(
                f"This teacher already has {load} periods that day", code="timetable.teacher_load"
            )
    row = (
        await db.execute(
            select(TimetableSlot).where(
                TimetableSlot.timetable_id == tt.id,
                TimetableSlot.section_id == section.id,
                TimetableSlot.day == day,
                TimetableSlot.period == period,
                TimetableSlot.subject_id == subject_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = TimetableSlot(
            id=uuid7(),
            org_id=tt.org_id,
            school_id=tt.school_id,
            timetable_id=tt.id,
            section_id=section.id,
            day=day,
            period=period,
            subject_id=subject_id,
            created_by=actor_id,
        )
        db.add(row)
        was = None
    else:
        was = {
            "teacher_id": str(row.teacher_id) if row.teacher_id else None,
            "room_id": str(row.room_id) if row.room_id else None,
            "locked": row.locked,
        }
    row.group_id, row.teacher_id, row.room_id, row.locked = cs.group_id, teacher_id, room_id, locked
    row.updated_by = actor_id
    await db.flush()
    await audit(
        db,
        "timetable.slot.set",
        target_type="timetable",
        target_id=tt.id,
        school_id=tt.school_id,
        changes={
            "slot_id": str(row.id),
            "section_id": str(section.id),
            "day": day,
            "period": period,
            "subject_id": str(subject_id),
            "from": was,
            "to": {
                "teacher_id": str(teacher_id) if teacher_id else None,
                "room_id": str(room_id) if room_id else None,
                "locked": locked,
            },
        },
    )
    return row


async def editable(db: AsyncSession, tt: Timetable, actor_id: uuid.UUID | None) -> Timetable:
    """Where a change to this timetable goes. A draft takes changes itself. The published
    timetable never changes in place: its changes go into a draft copy, made on the first
    change, and reach teachers and families only when that copy is published."""
    if tt.status == "archived":
        raise Conflict("An archived timetable can't change", code="timetable.archived")
    if tt.status == "draft":
        return tt
    draft = (
        await db.execute(
            select(Timetable)
            .where(Timetable.based_on_id == tt.id, Timetable.status == "draft")
            .order_by(Timetable.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if draft is not None:
        return draft
    draft = Timetable(
        id=uuid7(),
        org_id=tt.org_id,
        school_id=tt.school_id,
        year_id=tt.year_id,
        name=tt.name,
        bell_schedule_id=tt.bell_schedule_id,
        status="draft",
        based_on_id=tt.id,
        unplaced=tt.unplaced,
        created_by=actor_id,
    )
    db.add(draft)
    await db.flush()
    for slot in (
        await db.execute(select(TimetableSlot).where(TimetableSlot.timetable_id == tt.id))
    ).scalars():
        db.add(
            TimetableSlot(
                id=uuid7(),
                org_id=slot.org_id,
                school_id=slot.school_id,
                timetable_id=draft.id,
                section_id=slot.section_id,
                day=slot.day,
                period=slot.period,
                subject_id=slot.subject_id,
                group_id=slot.group_id,
                teacher_id=slot.teacher_id,
                room_id=slot.room_id,
                locked=slot.locked,
                created_by=actor_id,
            )
        )
    await db.flush()
    await audit(
        db,
        "timetable.draft_copied",
        target_type="timetable",
        target_id=draft.id,
        changes={"from": str(tt.id)},
    )
    return draft


async def cancel_substitutions(
    db: AsyncSession, subs: list[Substitution], why: str, actor_id: uuid.UUID | None
) -> int:
    """Removes cover that no longer has a period to cover, and tells the covering teacher."""
    for sub in subs:
        await emit(
            db,
            "timetable.substitution_cancelled",
            {
                "substitution_id": str(sub.id),
                "substitute_id": str(sub.substitute_id),
                "date": sub.on_date.isoformat(),
                "period": sub.period,
                "reason": why,
            },
        )
        await audit(
            db,
            "timetable.substitution.cancelled",
            target_type="substitution",
            target_id=sub.id,
            changes={"date": sub.on_date.isoformat(), "period": sub.period, "reason": why},
        )
        await db.delete(sub)
    await db.flush()
    return len(subs)


async def delete_slot(
    db: AsyncSession, tt: Timetable, where: dict[str, Any], actor_id: uuid.UUID | None
) -> int:
    """Deletes a period from a draft. Any cover arranged for it is cancelled with it."""
    rows = list(
        (
            await db.execute(
                select(TimetableSlot).where(
                    TimetableSlot.timetable_id == tt.id,
                    *[getattr(TimetableSlot, k) == v for k, v in where.items()],
                )
            )
        ).scalars()
    )
    if not rows:
        return 0
    subs = list(
        (
            await db.execute(
                select(Substitution).where(Substitution.slot_id.in_([r.id for r in rows]))
            )
        ).scalars()
    )
    await cancel_substitutions(db, subs, "period removed", actor_id)
    for r in rows:
        await db.delete(r)
    await db.flush()
    await audit(
        db,
        "timetable.slot.removed",
        target_type="timetable",
        target_id=tt.id,
        school_id=tt.school_id,
        changes={
            **{k: str(v) for k, v in where.items()},
            "removed": [
                {
                    "slot_id": str(r.id),
                    "teacher_id": str(r.teacher_id) if r.teacher_id else None,
                    "room_id": str(r.room_id) if r.room_id else None,
                }
                for r in rows
            ],
        },
    )
    return len(rows)


async def _move_cover(
    db: AsyncSession, old_ids: list[uuid.UUID], new: Timetable, actor_id: uuid.UUID | None
) -> None:
    """Cover arranged on the timetable being replaced moves to the same period of the new
    one; cover for a period the new one no longer has is cancelled."""
    from app.modules.attendance.sheet import today

    if not old_ids:
        return
    future = list(
        (
            await db.execute(
                select(Substitution, TimetableSlot)
                .join(TimetableSlot, TimetableSlot.id == Substitution.slot_id)
                .where(TimetableSlot.timetable_id.in_(old_ids), Substitution.on_date >= today())
            )
        ).all()
    )
    if not future:
        return
    slots = {
        (s.section_id, s.day, s.period, s.subject_id): s
        for s in (
            await db.execute(select(TimetableSlot).where(TimetableSlot.timetable_id == new.id))
        ).scalars()
    }
    gone = []
    for sub, old in future:
        match = slots.get((old.section_id, old.day, old.period, old.subject_id))
        if match is None or match.teacher_id == sub.substitute_id:
            gone.append(sub)
        else:
            sub.slot_id, sub.absent_teacher_id = match.id, match.teacher_id
    await cancel_substitutions(db, gone, "timetable changed", actor_id)


DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MAX_CLASHES = 200


async def other_school_busy(
    db: AsyncSession, tt: Timetable, teachers: set[uuid.UUID]
) -> list[tuple[uuid.UUID, int, time, time, uuid.UUID]]:
    """When these teachers teach in the organisation's other schools, by the published
    timetables of years that overlap this one: (teacher, day, start, end, school)."""
    if not teachers:
        return []
    year = await db.get(AcademicYear, tt.year_id)
    assert year is not None
    rows = (
        await db.execute(
            select(TimetableSlot, Timetable)
            .join(Timetable, Timetable.id == TimetableSlot.timetable_id)
            .join(AcademicYear, AcademicYear.id == Timetable.year_id)
            .where(
                Timetable.status == "published",
                Timetable.school_id != tt.school_id,
                AcademicYear.start_date <= year.end_date,
                AcademicYear.end_date >= year.start_date,
                TimetableSlot.teacher_id.in_(teachers),
            )
        )
    ).all()
    bells: dict[uuid.UUID, BellSchedule | None] = {}
    out = []
    for slot, other in rows:
        if other.bell_schedule_id not in bells:
            bells[other.bell_schedule_id] = await db.get(BellSchedule, other.bell_schedule_id)
        b = bells[other.bell_schedule_id]
        when = period_times(b, slot.day).get(slot.period) if b else None
        if when is not None and slot.teacher_id is not None:
            out.append((slot.teacher_id, slot.day, when[0], when[1], other.school_id))
    return out


async def timetable_clashes(db: AsyncSession, tt: Timetable) -> list[dict[str, Any]]:
    """Everything that would stop this timetable being published: a section, teacher or
    room booked twice in one period, a period the bell schedule doesn't have that day, and
    a teacher who teaches in another school of the organisation at the same time."""
    from app.modules.platform.models import School

    bells = await db.get(BellSchedule, tt.bell_schedule_id)
    assert bells is not None
    slots = list(
        (
            await db.execute(select(TimetableSlot).where(TimetableSlot.timetable_id == tt.id))
        ).scalars()
    )
    sections = (
        {
            sec.id: (sec.display_name or {}).get("en") or sec.name
            for sec in (
                await db.execute(
                    select(Section).where(Section.id.in_({x.section_id for x in slots}))
                )
            ).scalars()
        }
        if slots
        else {}
    )
    subjects = (
        {
            sub.id: sub.code
            for sub in (
                await db.execute(
                    select(Subject).where(Subject.id.in_({x.subject_id for x in slots}))
                )
            ).scalars()
        }
        if slots
        else {}
    )
    teachers = await _teacher_names(db, {x.teacher_id for x in slots if x.teacher_id})
    rooms = await _room_codes(db, {x.room_id for x in slots if x.room_id})
    out: list[dict[str, Any]] = []

    def add(kind: str, day: int, period: int, group: list[TimetableSlot], **extra: Any) -> None:
        out.append(
            {
                "kind": kind,
                "day": day,
                "day_name": DAY_NAMES[day],
                "period": period,
                "lessons": [
                    {
                        "slot_id": str(x.id),
                        "section_id": str(x.section_id),
                        "section": sections.get(x.section_id),
                        "subject": subjects.get(x.subject_id),
                        "teacher_id": str(x.teacher_id) if x.teacher_id else None,
                        "teacher": teachers.get(x.teacher_id) if x.teacher_id else None,
                        "room": rooms.get(x.room_id) if x.room_id else None,
                    }
                    for x in group
                ],
                **extra,
            }
        )

    by_time: dict[tuple[int, int], list[TimetableSlot]] = {}
    for x in slots:
        if x.day not in bells.days or x.period not in period_numbers(bells, x.day):
            add("outside_bells", x.day, x.period, [x])
            continue
        by_time.setdefault((x.day, x.period), []).append(x)
    for (day, period), group in sorted(by_time.items()):
        per_section: dict[uuid.UUID, list[TimetableSlot]] = {}
        for x in group:
            per_section.setdefault(x.section_id, []).append(x)
        for same in per_section.values():
            # an elective group is one block: its subjects share the period by design
            blocks = {x.group_id if x.group_id else x.id for x in same}
            if len(blocks) > 1:
                add("section_busy", day, period, same)
        for field, kind in (("teacher_id", "teacher_busy"), ("room_id", "room_busy")):
            seen: dict[uuid.UUID, list[TimetableSlot]] = {}
            for x in group:
                v = getattr(x, field)
                if v is not None:
                    seen.setdefault(v, []).append(x)
            for same in seen.values():
                if len(same) > 1:
                    add(kind, day, period, same)
    busy = await other_school_busy(db, tt, {x.teacher_id for x in slots if x.teacher_id})
    if busy:
        names = {
            sch.id: (sch.name or {}).get("en") or sch.code
            for sch in (
                await db.execute(select(School).where(School.id.in_({b[4] for b in busy})))
            ).scalars()
        }
        for x in slots:
            when = period_times(bells, x.day).get(x.period)
            if when is None or x.teacher_id is None:
                continue
            hit = next(
                (
                    b
                    for b in busy
                    if b[0] == x.teacher_id and b[1] == x.day and b[2] < when[1] and when[0] < b[3]
                ),
                None,
            )
            if hit is not None:
                add(
                    "teacher_other_school",
                    x.day,
                    x.period,
                    [x],
                    other_school=names.get(hit[4]),
                    other_time=f"{hit[2].strftime('%H:%M')}-{hit[3].strftime('%H:%M')}",
                )
    return out[:MAX_CLASHES]


async def publish(db: AsyncSession, tt: Timetable, actor_id: uuid.UUID | None) -> Timetable:
    if tt.status != "draft":
        raise Conflict("Only a draft can be published", code="timetable.not_draft")
    n = (
        await db.execute(select(func.count()).where(TimetableSlot.timetable_id == tt.id))
    ).scalar_one()
    if not n:
        raise Conflict("This timetable has no periods yet", code="timetable.empty")
    found = await timetable_clashes(db, tt)
    if found:
        raise Conflict(
            f"This timetable has {len(found)} clash{'es' if len(found) != 1 else ''} to fix first",
            code="timetable.clashes",
            details={"clashes": found},
        )
    old = list(
        (
            await db.execute(
                select(Timetable.id).where(
                    Timetable.year_id == tt.year_id,
                    Timetable.status == "published",
                    Timetable.id != tt.id,
                )
            )
        ).scalars()
    )
    await db.execute(
        update(Timetable)
        .where(
            Timetable.year_id == tt.year_id, Timetable.status == "published", Timetable.id != tt.id
        )
        .values(status="archived")
    )
    await db.flush()
    tt.status, tt.published_at = "published", datetime.now(UTC)
    await db.flush()
    await _move_cover(db, old, tt, actor_id)
    await emit(
        db, "timetable.published", {"timetable_id": str(tt.id), "school_id": str(tt.school_id)}
    )
    await audit(
        db, "timetable.published", target_type="timetable", target_id=tt.id, changes={"slots": n}
    )
    return tt


async def published(db: AsyncSession, year_id: uuid.UUID) -> Timetable | None:
    return (
        await db.execute(
            select(Timetable).where(Timetable.year_id == year_id, Timetable.status == "published")
        )
    ).scalar_one_or_none()


async def _teacher_names(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Display names of the teachers on a timetable, so viewers need no staff list."""
    from app.modules.identity.models import Person, UserAccount
    from app.modules.people.students import full_name

    if not ids:
        return {}
    rows = await db.execute(
        select(UserAccount.id, Person)
        .join(Person, Person.id == UserAccount.person_id)
        .where(UserAccount.id.in_(ids))
    )
    return {aid: full_name(p) for aid, p in rows.all()}


async def _room_codes(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await db.execute(select(Room.id, Room.code).where(Room.id.in_(ids)))
    return {rid: code for rid, code in rows.all()}


async def grid(
    db: AsyncSession,
    tt: Timetable,
    section_id: uuid.UUID | None = None,
    teacher_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    bells = await db.get(BellSchedule, tt.bell_schedule_id)
    assert bells is not None
    stmt = (
        select(TimetableSlot, Subject, Section)
        .join(Subject, Subject.id == TimetableSlot.subject_id)
        .join(Section, Section.id == TimetableSlot.section_id)
        .where(TimetableSlot.timetable_id == tt.id)
    )
    if section_id:
        stmt = stmt.where(TimetableSlot.section_id == section_id)
    if teacher_id:
        stmt = stmt.where(TimetableSlot.teacher_id == teacher_id)
    rows = (await db.execute(stmt.order_by(TimetableSlot.day, TimetableSlot.period))).all()
    names = await _teacher_names(db, {s.teacher_id for s, _, _ in rows if s.teacher_id})
    rooms = await _room_codes(db, {s.room_id for s, _, _ in rows if s.room_id})
    return {
        "timetable_id": str(tt.id),
        "status": tt.status,
        "name": tt.name,
        "based_on_id": str(tt.based_on_id) if tt.based_on_id else None,
        "published_at": tt.published_at.isoformat() if tt.published_at else None,
        "days": bells.days,
        "periods": bells.periods,
        # a half day runs on its own shorter list of periods
        "half_days": bells.half_days or [],
        "half_day_periods": bells.half_day_periods or [],
        "slots": [
            {
                "id": str(s.id),
                "day": s.day,
                "period": s.period,
                "section_id": str(s.section_id),
                "section": (sec.display_name or {}).get("en"),
                "subject_id": str(s.subject_id),
                "subject": sub.code,
                "subject_name": (sub.name or {}).get("en") or sub.code,
                "teacher_id": str(s.teacher_id) if s.teacher_id else None,
                "teacher": names.get(s.teacher_id) if s.teacher_id else None,
                "room_id": str(s.room_id) if s.room_id else None,
                "room": rooms.get(s.room_id) if s.room_id else None,
                "locked": s.locked,
            }
            for s, sub, sec in rows
        ],
        "unplaced": tt.unplaced,
    }


# Substitutions --------------------------------------------------------------------------


async def suggest(
    db: AsyncSession, year: AcademicYear, on: date, teacher_id: uuid.UUID
) -> list[dict[str, Any]]:
    """The away teacher's periods that day, each with free teachers, fewest periods first."""
    tt = await published(db, year.id)
    if tt is None:
        raise Conflict("No timetable is published for this year", code="timetable.none")
    day = on.weekday()
    if not await school_day_any(db, year, on):
        return []
    theirs = (
        await db.execute(
            select(TimetableSlot, Subject)
            .join(Subject, Subject.id == TimetableSlot.subject_id)
            .where(
                TimetableSlot.timetable_id == tt.id,
                TimetableSlot.teacher_id == teacher_id,
                TimetableSlot.day == day,
            )
            .order_by(TimetableSlot.period)
        )
    ).all()
    if not theirs:
        return []
    staff = set(
        (
            await db.execute(
                select(TeachingAssignment.account_id).where(
                    TeachingAssignment.year_id == year.id,
                    TeachingAssignment.account_id != teacher_id,
                    TeachingAssignment.valid_from <= on,
                    (TeachingAssignment.valid_until.is_(None))
                    | (TeachingAssignment.valid_until >= on),
                )
            )
        ).scalars()
    )
    busy: dict[uuid.UUID, set[int]] = {}
    for t, p in (
        await db.execute(
            select(TimetableSlot.teacher_id, TimetableSlot.period).where(
                TimetableSlot.timetable_id == tt.id,
                TimetableSlot.day == day,
                TimetableSlot.teacher_id.is_not(None),
            )
        )
    ).all():
        if t is not None:
            busy.setdefault(t, set()).add(p)
    for t, p in (
        await db.execute(
            select(Substitution.substitute_id, Substitution.period).where(
                Substitution.on_date == on
            )
        )
    ).all():
        busy.setdefault(t, set()).add(p)
    away = await _away(db, on)
    taught = await _can_teach(db, staff)
    taken = {
        (s, p)
        for s, p in (
            await db.execute(
                select(Substitution.section_id, Substitution.period).where(
                    Substitution.on_date == on
                )
            )
        ).all()
    }
    out = []
    for slot, sub in theirs:
        free = [t for t in staff if slot.period not in busy.get(t, set()) and t not in away]
        free.sort(
            key=lambda t: (sub.code not in taught.get(t, set()), len(busy.get(t, set())), str(t))
        )
        out.append(
            {
                "slot_id": str(slot.id),
                "section_id": str(slot.section_id),
                "period": slot.period,
                "subject": sub.code,
                "covered": (slot.section_id, slot.period) in taken,
                "candidates": [
                    {
                        "teacher_id": str(t),
                        "periods_that_day": len(busy.get(t, set())),
                        "teaches_subject": sub.code in taught.get(t, set()),
                    }
                    for t in free[:5]
                ],
            }
        )
    return out


async def _away(db: AsyncSession, on: date) -> set[uuid.UUID]:
    """Accounts of staff who are away that day: marked absent, on leave or on duty
    elsewhere, or with leave approved for it."""
    from app.modules.attendance.models import LeaveRequest, StaffDay
    from app.modules.people.models import StaffProfile

    marked = await db.execute(
        select(StaffProfile.account_id)
        .join(StaffDay, StaffDay.staff_id == StaffProfile.id)
        .where(StaffDay.on_date == on, StaffDay.status.in_(("absent", "leave", "on_duty")))
    )
    leave = await db.execute(
        select(StaffProfile.account_id)
        .join(LeaveRequest, LeaveRequest.staff_id == StaffProfile.id)
        .where(
            LeaveRequest.status == "approved",
            LeaveRequest.from_date <= on,
            LeaveRequest.to_date >= on,
        )
    )
    return set(marked.scalars()) | set(leave.scalars())


async def school_day_any(db: AsyncSession, year: AcademicYear, on: date) -> bool:
    """Whether the school is open that day for anyone (a class may still be off)."""
    from app.modules.academic import calendar

    return await calendar.is_working_day(db, year, on, calendar.Target())


async def school_day(db: AsyncSession, year: AcademicYear, on: date, section_id: uuid.UUID) -> bool:
    from app.modules.academic import calendar

    section = await db.get(Section, section_id)
    target = calendar.Target(class_id=section.class_id if section else None, section_id=section_id)
    return await calendar.is_working_day(db, year, on, target)


async def works_here(db: AsyncSession, year: AcademicYear, account_id: uuid.UUID, on: date) -> bool:
    """Whether someone works at the year's school: teaches there that day, or is on its
    staff."""
    from app.modules.people.models import StaffProfile

    teaches = (
        await db.execute(
            select(TeachingAssignment.id).where(
                TeachingAssignment.year_id == year.id,
                TeachingAssignment.account_id == account_id,
                TeachingAssignment.valid_from <= on,
                (TeachingAssignment.valid_until.is_(None)) | (TeachingAssignment.valid_until >= on),
            )
        )
    ).first()
    if teaches:
        return True
    staff = (
        await db.execute(
            select(StaffProfile.id).where(
                StaffProfile.account_id == account_id,
                StaffProfile.main_school_id == year.school_id,
                StaffProfile.status != "left",
            )
        )
    ).first()
    return staff is not None


async def _can_teach(db: AsyncSession, accounts: set[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    from app.modules.people.models import StaffProfile

    if not accounts:
        return {}
    rows = await db.execute(
        select(StaffProfile.account_id, StaffProfile.can_teach).where(
            StaffProfile.account_id.in_(accounts)
        )
    )
    return {a: {str(c) for c in (codes or [])} for a, codes in rows.all()}


async def substitute(
    db: AsyncSession,
    year: AcademicYear,
    on: date,
    slot: TimetableSlot,
    substitute_id: uuid.UUID,
    reason: str | None,
    actor_id: uuid.UUID | None,
) -> Substitution:
    tt = await published(db, year.id)
    if tt is None or slot.timetable_id != tt.id or slot.day != on.weekday():
        raise ValidationFailed(
            "That period isn't on the published timetable that day", code="timetable.not_that_day"
        )
    if substitute_id == slot.teacher_id:
        raise ValidationFailed(
            "Pick someone other than the usual teacher", code="timetable.same_teacher"
        )
    bells = await db.get(BellSchedule, tt.bell_schedule_id)
    if bells is None or slot.period not in period_numbers(bells, on.weekday()):
        raise ValidationFailed("That period doesn't run that day", code="timetable.not_that_day")
    if not await school_day(db, year, on, slot.section_id):
        raise ValidationFailed("The school is closed that day", code="timetable.not_school_day")
    if not await works_here(db, year, substitute_id, on):
        raise ValidationFailed(
            "That person doesn't work at this school", code="timetable.substitute_not_here"
        )
    if substitute_id in await _away(db, on):
        raise Conflict(
            "That teacher is absent or on leave that day", code="timetable.substitute_away"
        )
    own = (
        await db.execute(
            select(TimetableSlot.id).where(
                TimetableSlot.timetable_id == tt.id,
                TimetableSlot.teacher_id == substitute_id,
                TimetableSlot.day == slot.day,
                TimetableSlot.period == slot.period,
            )
        )
    ).first()
    if own:
        raise Conflict("That teacher has a class of their own then", code="timetable.clash")
    await db.execute(
        delete(Substitution).where(
            Substitution.on_date == on,
            Substitution.section_id == slot.section_id,
            Substitution.period == slot.period,
        )
    )
    clash = (
        await db.execute(
            select(Substitution.id).where(
                Substitution.on_date == on,
                Substitution.substitute_id == substitute_id,
                Substitution.period == slot.period,
            )
        )
    ).first()
    if clash:
        raise Conflict(
            "That teacher is already covering another class then", code="timetable.clash"
        )
    row = Substitution(
        id=uuid7(),
        org_id=slot.org_id,
        school_id=slot.school_id,
        on_date=on,
        section_id=slot.section_id,
        period=slot.period,
        slot_id=slot.id,
        absent_teacher_id=slot.teacher_id,
        substitute_id=substitute_id,
        reason=reason,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await emit(
        db,
        "timetable.substitution",
        {
            "substitution_id": str(row.id),
            "substitute_id": str(substitute_id),
            "date": on.isoformat(),
            "period": slot.period,
        },
    )
    return row


async def cancel_one(
    db: AsyncSession, sub: Substitution, reason: str | None, actor_id: uuid.UUID | None
) -> None:
    """Cancels cover arranged by mistake or no longer needed. Cover on a past day is part
    of the record and stays."""
    from app.core.clock import school_today

    if sub.on_date < school_today():
        raise Conflict("Cover on a past day can't be cancelled", code="timetable.sub_past")
    await cancel_substitutions(db, [sub], reason or "cancelled", actor_id)
