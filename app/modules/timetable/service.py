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


def period_numbers(b: BellSchedule) -> list[int]:
    return [int(p["n"]) for p in b.periods if "n" in p]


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
    if day not in bells.days or period not in period_numbers(bells):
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


async def publish(db: AsyncSession, tt: Timetable, actor_id: uuid.UUID | None) -> Timetable:
    if tt.status != "draft":
        raise Conflict("Only a draft can be published", code="timetable.not_draft")
    n = (
        await db.execute(select(func.count()).where(TimetableSlot.timetable_id == tt.id))
    ).scalar_one()
    if not n:
        raise Conflict("This timetable has no periods yet", code="timetable.empty")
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
    try:
        from app.modules.attendance.models import StaffDay
        from app.modules.people.models import StaffProfile
    except ImportError:  # pragma: no cover
        return set()
    rows = await db.execute(
        select(StaffProfile.account_id)
        .join(StaffDay, StaffDay.staff_id == StaffProfile.id)
        .where(StaffDay.on_date == on, StaffDay.status.in_(("absent", "leave", "on_duty")))
    )
    return set(rows.scalars())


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
