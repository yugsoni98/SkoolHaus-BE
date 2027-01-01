"""Year rollover: next year's structure from this year's, in one transaction.

A dry run walks exactly the same steps without writing, so its summary matches the real run.
Running it again for the same year creates nothing new.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, ValidationFailed
from app.modules.academic.models import (
    AcademicTerm,
    AcademicYear,
    CalendarEntry,
    ClassSubject,
    PromotionMap,
    SchoolClass,
    Section,
    SubjectGroup,
    TeachingAssignment,
)
from app.modules.academic.structure import bump
from app.modules.academic.years import _check_dates, year_name
from app.modules.audit.writer import audit
from app.modules.platform.lists import GRADE_CODES


def shift(d: date, years: int = 1) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # February 29
        return d.replace(year=d.year + years, day=28)


@dataclass
class Options:
    start: date | None = None
    end: date | None = None
    name: str | None = None
    copy_teachers: bool = True
    skip_section_ids: set[uuid.UUID] = field(default_factory=set)


@dataclass
class Summary:
    year: dict[str, Any]
    counts: dict[str, int]
    promotion: list[dict[str, Any]]
    created: bool
    new_year_id: uuid.UUID | None = None

    def out(self) -> dict[str, Any]:
        return {
            "year": self.year,
            "counts": self.counts,
            "promotion": self.promotion,
            "created": self.created,
            "new_year_id": str(self.new_year_id) if self.new_year_id else None,
        }


async def _existing(db: AsyncSession, year: AcademicYear) -> AcademicYear | None:
    to_year = (
        await db.execute(
            select(PromotionMap.to_year_id).where(PromotionMap.from_year_id == year.id).limit(1)
        )
    ).scalar_one_or_none()
    return await db.get(AcademicYear, to_year) if to_year else None


async def rollover(
    db: AsyncSession, year: AcademicYear, opts: Options, dry_run: bool, actor_id: uuid.UUID | None
) -> Summary:
    done = await _existing(db, year)
    if done is not None:
        return Summary(
            {
                "name": done.name,
                "start_date": done.start_date.isoformat(),
                "end_date": done.end_date.isoformat(),
            },
            {},
            [],
            False,
            done.id,
        )
    start = opts.start or shift(year.start_date)
    end = opts.end or shift(year.end_date)
    if start <= year.end_date:
        raise ValidationFailed(
            "The new year must start after this one ends", code="academic.rollover_dates"
        )
    _check_dates(start, end)
    years_ahead = start.year - year.start_date.year or 1
    new = AcademicYear(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        name=opts.name or year_name(start, end),
        start_date=start,
        end_date=end,
        status="planning",
        board=year.board,
        created_by=actor_id,
    )
    rows: list[Any] = [new]
    counts = {
        "terms": 0,
        "classes": 0,
        "sections": 0,
        "subject_groups": 0,
        "plan_lines": 0,
        "teaching_assignments": 0,
        "calendar_entries": 0,
    }

    def clamp(d: date) -> date:
        return min(max(d, start), end)

    for t in (
        await db.execute(
            select(AcademicTerm)
            .where(AcademicTerm.year_id == year.id)
            .order_by(AcademicTerm.start_date)
        )
    ).scalars():
        rows.append(
            AcademicTerm(
                id=uuid7(),
                org_id=new.org_id,
                school_id=new.school_id,
                year_id=new.id,
                name=t.name,
                kind=t.kind,
                position=t.position,
                start_date=clamp(shift(t.start_date, years_ahead)),
                end_date=clamp(shift(t.end_date, years_ahead)),
            )
        )
        counts["terms"] += 1

    class_map: dict[uuid.UUID, SchoolClass] = {}
    old_classes = list(
        (
            await db.execute(
                select(SchoolClass).where(
                    SchoolClass.year_id == year.id, SchoolClass.status == "open"
                )
            )
        ).scalars()
    )
    for c in old_classes:
        nc = SchoolClass(
            id=uuid7(),
            org_id=new.org_id,
            school_id=new.school_id,
            year_id=new.id,
            grade_level=c.grade_level,
            name=c.name,
            board=c.board,
            position=c.position,
            created_by=actor_id,
        )
        class_map[c.id] = nc
        rows.append(nc)
        counts["classes"] += 1

    section_map: dict[uuid.UUID, uuid.UUID] = {}
    for s in (
        await db.execute(
            select(Section).where(Section.year_id == year.id, Section.status == "open")
        )
    ).scalars():
        if s.id in opts.skip_section_ids or s.class_id not in class_map:
            continue
        ns = Section(
            id=uuid7(),
            org_id=new.org_id,
            school_id=new.school_id,
            year_id=new.id,
            class_id=class_map[s.class_id].id,
            name=s.name,
            display_name=s.display_name,
            normal_limit=s.normal_limit,
            hard_limit=s.hard_limit,
            stream_id=s.stream_id,
            medium=s.medium,
            room=s.room,
            custom=s.custom,
            created_by=actor_id,
        )
        section_map[s.id] = ns.id
        rows.append(ns)
        counts["sections"] += 1

    group_map: dict[uuid.UUID, uuid.UUID] = {}
    for g in (
        await db.execute(select(SubjectGroup).where(SubjectGroup.class_id.in_(class_map)))
    ).scalars():
        ng = SubjectGroup(
            id=uuid7(),
            org_id=new.org_id,
            school_id=new.school_id,
            class_id=class_map[g.class_id].id,
            key=g.key,
            name=g.name,
            min_choose=g.min_choose,
            max_choose=g.max_choose,
            weight_hint=g.weight_hint,
        )
        group_map[g.id] = ng.id
        rows.append(ng)
        counts["subject_groups"] += 1
    for ln in (
        await db.execute(select(ClassSubject).where(ClassSubject.class_id.in_(class_map)))
    ).scalars():
        kept = [
            str(section_map[uuid.UUID(x)]) for x in ln.section_ids if uuid.UUID(x) in section_map
        ]
        if ln.section_ids and not kept:
            continue  # only skipped sections took it
        rows.append(
            ClassSubject(
                id=uuid7(),
                org_id=new.org_id,
                school_id=new.school_id,
                class_id=class_map[ln.class_id].id,
                subject_id=ln.subject_id,
                requirement=ln.requirement,
                group_id=group_map.get(ln.group_id) if ln.group_id else None,
                language_slot=ln.language_slot,
                periods_per_week=ln.periods_per_week,
                assessed=ln.assessed,
                section_ids=kept,
                stream_ids=ln.stream_ids,
            )
        )
        counts["plan_lines"] += 1

    if opts.copy_teachers:
        for a in (
            await db.execute(
                select(TeachingAssignment).where(
                    TeachingAssignment.year_id == year.id,
                    (TeachingAssignment.valid_until.is_(None))
                    | (TeachingAssignment.valid_until >= year.end_date),
                )
            )
        ).scalars():
            if a.section_id not in section_map:
                continue
            rows.append(
                TeachingAssignment(
                    id=uuid7(),
                    org_id=new.org_id,
                    school_id=new.school_id,
                    year_id=new.id,
                    account_id=a.account_id,
                    section_id=section_map[a.section_id],
                    subject_id=a.subject_id,
                    kind=a.kind,
                    valid_from=start,
                    created_by=actor_id,
                )
            )
            counts["teaching_assignments"] += 1

    for e in (
        await db.execute(
            select(CalendarEntry).where(
                CalendarEntry.year_id == year.id, CalendarEntry.repeats_yearly.is_(True)
            )
        )
    ).scalars():
        s_, e_ = shift(e.start_date, years_ahead), shift(e.end_date, years_ahead)
        if s_ < start or e_ > end:
            continue
        rows.append(
            CalendarEntry(
                id=uuid7(),
                org_id=new.org_id,
                school_id=new.school_id,
                year_id=new.id,
                kind=e.kind,
                title=e.title,
                start_date=s_,
                end_date=e_,
                class_ids=[
                    str(class_map[uuid.UUID(x)].id)
                    for x in e.class_ids
                    if uuid.UUID(x) in class_map
                ],
                section_ids=[
                    str(section_map[uuid.UUID(x)])
                    for x in e.section_ids
                    if uuid.UUID(x) in section_map
                ],
                repeats_yearly=True,
                note=e.note,
                created_by=actor_id,
            )
        )
        counts["calendar_entries"] += 1

    # Each class moves to the next grade's class in the new year. Where there is none (a
    # school that opens class 7 next year) the pupils are unplaced until staff add it or
    # choose; only class 12, the last grade there is, leaves the school by default.
    by_grade = {
        (c.grade_level, c.board): nc for c, nc in ((c, class_map[c.id]) for c in old_classes)
    }
    promotion = []
    for c in old_classes:
        idx = GRADE_CODES.index(c.grade_level)
        last = idx + 1 >= len(GRADE_CODES)
        nxt = None if last else by_grade.get((GRADE_CODES[idx + 1], c.board))
        rows.append(
            PromotionMap(
                id=uuid7(),
                org_id=new.org_id,
                school_id=new.school_id,
                from_year_id=year.id,
                to_year_id=new.id,
                from_class_id=c.id,
                to_class_id=nxt.id if nxt else None,
                leaves=last,
            )
        )
        promotion.append(
            {
                "from": c.name,
                "from_class_id": str(c.id),
                "from_grade": c.grade_level,
                "to": nxt.name if nxt else None,
                "leaves": last,
                "unplaced": nxt is None and not last,
            }
        )

    summary = Summary(
        {"name": new.name, "start_date": start.isoformat(), "end_date": end.isoformat()},
        counts,
        promotion,
        not dry_run,
        None if dry_run else new.id,
    )
    if dry_run:
        return summary
    db.add(new)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "The new year overlaps an existing year or its name is taken",
            code="academic.year_overlap",
        ) from exc
    for kind in (
        AcademicTerm,
        SchoolClass,
        Section,
        SubjectGroup,
        ClassSubject,
        TeachingAssignment,
        CalendarEntry,
        PromotionMap,
    ):
        db.add_all([r for r in rows if isinstance(r, kind)])
        await db.flush()
    await bump(new.id)
    await emit(
        db, "academic.year.rolled_over", {"from_year_id": str(year.id), "to_year_id": str(new.id)}
    )
    await audit(
        db,
        "academic.year.rolled_over",
        target_type="academic_year",
        target_id=new.id,
        changes={"from_year": str(year.id), **counts, "copy_teachers": opts.copy_teachers},
    )
    return summary
