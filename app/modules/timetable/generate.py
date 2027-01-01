"""Builds a draft timetable from each class's periods per week and its teachers.

Every class subject becomes that many lessons with the section's teacher for it. An
elective group (pupils pick one subject of it) becomes one block: all its subjects in the
same period, each with its own teacher. Lessons are placed hardest first, into the day the
section has least of that subject, at the earliest period where the section and every
teacher are free and the limits hold. Several orders are tried and the best kept. Locked
slots stay where they are. What can't be placed is listed with the reason."""

import random
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.modules.academic.models import (
    AcademicYear,
    ClassSubject,
    Section,
    Subject,
    TeachingAssignment,
)
from app.modules.timetable.models import BellSchedule, Timetable, TimetableSlot
from app.modules.timetable.service import other_school_busy, period_numbers, period_times
from app.modules.timetable.settings import TimetableSettings


@dataclass(frozen=True)
class Lesson:
    section_id: uuid.UUID
    key: uuid.UUID  # the subject, or the elective group
    group_id: uuid.UUID | None
    members: tuple[tuple[uuid.UUID, uuid.UUID | None], ...]  # (subject, teacher)
    label: str


class Board:
    def __init__(self, settings: TimetableSettings) -> None:
        self.s = settings
        self.section: set[tuple[uuid.UUID, int, int]] = set()
        self.teacher: set[tuple[uuid.UUID, int, int]] = set()
        self.load: dict[tuple[uuid.UUID, int], int] = defaultdict(int)
        self.subject_day: dict[tuple[uuid.UUID, uuid.UUID, int], int] = defaultdict(int)
        self.section_day: dict[tuple[uuid.UUID, int], int] = defaultdict(int)

    def run_ok(self, t: uuid.UUID, day: int, period: int, periods: list[int]) -> bool:
        run = 1
        i = periods.index(period)
        for step in (-1, 1):
            j = i + step
            while 0 <= j < len(periods) and (t, day, periods[j]) in self.teacher:
                run += 1
                j += step
        return run <= self.s.max_in_a_row

    def fits(self, lesson: Lesson, day: int, period: int, periods: list[int]) -> str | None:
        if (lesson.section_id, day, period) in self.section:
            return "section"
        for _, t in lesson.members:
            if t is None:
                continue
            if (t, day, period) in self.teacher:
                return "teacher"
            if self.load[(t, day)] >= self.s.max_periods_per_day:
                return "limit"
            if not self.run_ok(t, day, period, periods):
                return "limit"
        if (
            self.subject_day[(lesson.section_id, lesson.key, day)]
            >= self.s.max_same_subject_per_day
        ):
            return "limit"
        return None

    def put(self, lesson: Lesson, day: int, period: int) -> None:
        self.section.add((lesson.section_id, day, period))
        for _, t in lesson.members:
            if t is not None:
                self.teacher.add((t, day, period))
                self.load[(t, day)] += 1
        self.subject_day[(lesson.section_id, lesson.key, day)] += 1
        self.section_day[(lesson.section_id, day)] += 1


async def lessons_for(
    db: AsyncSession, year: AcademicYear
) -> tuple[list[Lesson], list[dict[str, Any]]]:
    sections = (
        (
            await db.execute(
                select(Section).where(Section.year_id == year.id, Section.status == "open")
            )
        )
        .scalars()
        .all()
    )
    by_class: dict[uuid.UUID, list[ClassSubject]] = defaultdict(list)
    for cs in (
        await db.execute(
            select(ClassSubject).where(
                ClassSubject.class_id.in_({s.class_id for s in sections}),
                ClassSubject.periods_per_week > 0,
            )
        )
    ).scalars():
        by_class[cs.class_id].append(cs)
    codes = {s.id: s.code for s in (await db.execute(select(Subject))).scalars()}
    teach: dict[tuple[uuid.UUID, uuid.UUID], uuid.UUID] = {}
    for ta in (
        await db.execute(
            select(TeachingAssignment).where(
                TeachingAssignment.year_id == year.id,
                TeachingAssignment.subject_id.is_not(None),
                TeachingAssignment.valid_until.is_(None),
            )
        )
    ).scalars():
        assert ta.subject_id is not None
        teach[(ta.section_id, ta.subject_id)] = ta.account_id
    out: list[Lesson] = []
    gaps: list[dict[str, Any]] = []
    for sec in sections:
        name = (sec.display_name or {}).get("en", "")
        groups: dict[uuid.UUID, list[ClassSubject]] = defaultdict(list)
        for cs in by_class[sec.class_id]:
            if cs.section_ids and str(sec.id) not in cs.section_ids:
                continue
            if cs.group_id:
                groups[cs.group_id].append(cs)
                continue
            t = teach.get((sec.id, cs.subject_id))
            if t is None:
                gaps.append(
                    {
                        "section": name,
                        "subject": codes.get(cs.subject_id),
                        "reason": "no teacher assigned",
                    }
                )
            out += [
                Lesson(
                    sec.id,
                    cs.subject_id,
                    None,
                    ((cs.subject_id, t),),
                    f"{name} {codes.get(cs.subject_id)}",
                )
            ] * cs.periods_per_week
        for gid, members in groups.items():
            n = max(m.periods_per_week for m in members)
            mem = tuple((m.subject_id, teach.get((sec.id, m.subject_id))) for m in members)
            label = f"{name} " + "/".join(str(codes.get(m.subject_id)) for m in members)
            out += [Lesson(sec.id, gid, gid, mem, label)] * n
    return out, gaps


def place(
    lessons: list[Lesson],
    days: list[int],
    periods: dict[int, list[int]],
    settings: TimetableSettings,
    locked: list[TimetableSlot],
    seed: int,
    blocked: set[tuple[uuid.UUID, int, int]] | None = None,
) -> tuple[list[tuple[Lesson, int, int]], list[tuple[Lesson, str]]]:
    """periods: each day's own periods (a half day has fewer). blocked: (teacher, day,
    period) when a teacher is teaching in another school."""
    rng = random.Random(seed)  # noqa: S311 - ordering only, not security
    board = Board(settings)
    board.teacher |= blocked or set()
    for s in locked:  # locked slots are on the board first
        key = s.group_id or s.subject_id
        board.put(
            Lesson(s.section_id, key, s.group_id, ((s.subject_id, s.teacher_id),), ""),
            s.day,
            s.period,
        )
    done_locked: dict[tuple[uuid.UUID, uuid.UUID], int] = defaultdict(int)
    for s in locked:
        done_locked[(s.section_id, s.group_id or s.subject_id)] += 1
    load: dict[uuid.UUID, int] = defaultdict(int)
    for les in lessons:
        for _, t in les.members:
            if t:
                load[t] += 1
    todo = []
    for les in lessons:  # what the locked slots already cover is not placed again
        k = (les.section_id, les.key)
        if done_locked[k] > 0:
            done_locked[k] -= 1
            continue
        todo.append(les)
    keyed = [
        (-max((load[t] for _, t in les.members if t), default=0), rng.random(), les) for les in todo
    ]
    keyed.sort(key=lambda x: (x[0], x[1]))
    placed, missed = [], []
    for _, _, les in keyed:
        order = sorted(
            days,
            key=lambda d: (
                board.subject_day[(les.section_id, les.key, d)],
                board.section_day[(les.section_id, d)],
                rng.random(),
            ),
        )
        why = "section"
        for d in order:
            for p in periods[d]:
                r = board.fits(les, d, p, periods[d])
                if r is None:
                    board.put(les, d, p)
                    placed.append((les, d, p))
                    break
                if r != "section":
                    why = r
            else:
                continue
            break
        else:
            missed.append((les, why))
    return placed, missed


async def _busy_elsewhere(
    db: AsyncSession, tt: Timetable, bells: BellSchedule, lessons: list[Lesson]
) -> set[tuple[uuid.UUID, int, int]]:
    """The periods of this schedule when a teacher is teaching in another school of the
    organisation, so the solver leaves them free."""
    teachers = {t for les in lessons for _, t in les.members if t}
    out: set[tuple[uuid.UUID, int, int]] = set()
    busy = await other_school_busy(db, tt, teachers)
    for t, day, start, end, _school in busy:
        for n, (a, b) in period_times(bells, day).items():
            if a < end and start < b:
                out.add((t, day, n))
    return out


REASONS = {
    "section": "the section has no free period left",
    "teacher": "no period when the section and the teacher are both free",
    "limit": "the daily limits for the teacher or subject leave no room",
}


async def generate(
    db: AsyncSession, tt: Timetable, settings: TimetableSettings, actor_id: uuid.UUID | None
) -> dict[str, Any]:
    year = await db.get(AcademicYear, tt.year_id)
    bells = await db.get(BellSchedule, tt.bell_schedule_id)
    assert year is not None
    assert bells is not None
    days = sorted(int(d) for d in bells.days)
    periods = {d: sorted(period_numbers(bells, d)) for d in days}
    lessons, gaps = await lessons_for(db, year)
    blocked = await _busy_elsewhere(db, tt, bells, lessons)
    locked = list(
        (
            await db.execute(
                select(TimetableSlot).where(
                    TimetableSlot.timetable_id == tt.id, TimetableSlot.locked.is_(True)
                )
            )
        ).scalars()
    )
    best: tuple[list[tuple[Lesson, int, int]], list[tuple[Lesson, str]]] | None = None
    for seed in range(settings.tries):
        got = place(lessons, days, periods, settings, locked, seed, blocked)
        if best is None or len(got[1]) < len(best[1]):
            best = got
        if not got[1]:
            break
    assert best is not None
    placed, missed = best
    await db.execute(
        delete(TimetableSlot).where(
            TimetableSlot.timetable_id == tt.id, TimetableSlot.locked.is_(False)
        )
    )
    rows = [
        {
            "id": uuid7(),
            "org_id": tt.org_id,
            "school_id": tt.school_id,
            "timetable_id": tt.id,
            "section_id": les.section_id,
            "day": d,
            "period": p,
            "subject_id": sub,
            "group_id": les.group_id,
            "teacher_id": t,
            "created_by": actor_id,
        }
        for les, d, p in placed
        for sub, t in les.members
    ]
    for i in range(0, len(rows), 1000):
        await db.execute(insert(TimetableSlot).values(rows[i : i + 1000]))
    tally: dict[tuple[str, str], int] = defaultdict(int)
    for les, why in missed:
        tally[(les.label, why)] += 1
    tt.unplaced = gaps + [
        {"lesson": lab, "periods": n, "reason": REASONS[w]} for (lab, w), n in sorted(tally.items())
    ]
    tt.generated_at = datetime.now(UTC)
    await db.flush()
    return {
        "lessons": len(lessons),
        "placed": len(placed),
        "unplaced": len(missed),
        "notes": tt.unplaced,
    }
