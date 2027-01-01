"""Classes, sections, streams and houses, with naming presets and the one-call tree."""

import json
import uuid
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.core.redis import get_redis
from app.modules.academic.models import (
    AcademicYear,
    House,
    SchoolClass,
    Section,
    Stream,
)
from app.modules.academic.settings import AcademicSettings
from app.modules.academic.years import require_open
from app.modules.audit.writer import audit
from app.modules.platform.lists import GRADE_CODES, GRADE_ORDER

ROMAN = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII")
PRE_PRIMARY = {
    "nursery": (
        {"en": "Nursery", "hi": "नर्सरी"},
        {"en": "LKG", "hi": "एलकेजी"},
        {"en": "UKG", "hi": "यूकेजी"},
    ),
    "balvatika": tuple({"en": f"Balvatika {n}", "hi": f"बालवाटिका {n}"} for n in (1, 2, 3)),
}
CACHE_TTL = 3600


def class_name(grade: str, naming: str, pre_primary: str) -> dict[str, str]:
    if grade.startswith("pp"):
        return dict(PRE_PRIMARY[pre_primary][int(grade[2:]) - 1])
    if naming == "roman":
        return {"en": ROMAN[int(grade) - 1]}
    return {"en": f"Class {grade}", "hi": f"कक्षा {grade}"}


# Version counter per year: any change to the year's structure bumps it, which retires the
# cached tree and changes the ETag.
async def bump(year_id: uuid.UUID) -> None:
    await get_redis().incr(f"structure_ver:{year_id}")


async def version(year_id: uuid.UUID) -> int:
    return int(await get_redis().get(f"structure_ver:{year_id}") or 0)


async def _flush_unique(db: AsyncSession, message: str, code: str) -> None:
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(message, code=code) from exc


async def add_class(
    db: AsyncSession,
    year: AcademicYear,
    grade: str,
    name: dict[str, str],
    board: str,
    actor_id: uuid.UUID | None,
) -> SchoolClass:
    require_open(year)
    if grade not in GRADE_CODES:
        raise ValidationFailed("Unknown grade level", code="academic.grade_unknown")
    row = SchoolClass(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        grade_level=grade,
        name=name,
        board=board,
        position=GRADE_ORDER[grade],
        created_by=actor_id,
    )
    db.add(row)
    await _flush_unique(db, "This year already has that class", "academic.class_exists")
    await bump(year.id)
    await audit(
        db,
        "academic.class.created",
        target_type="school_class",
        target_id=row.id,
        changes={"grade_level": grade, "name": name, "board": board},
    )
    return row


async def get_class(db: AsyncSession, class_id: uuid.UUID) -> SchoolClass:
    row = await db.get(SchoolClass, class_id)
    if row is None:
        raise NotFound(code="academic.class_not_found")
    return row


async def get_section(db: AsyncSession, section_id: uuid.UUID) -> Section:
    row = await db.get(Section, section_id)
    if row is None:
        raise NotFound(code="academic.section_not_found")
    return row


def check_limits(normal: int, hard: int, settings: AcademicSettings) -> None:
    if not 1 <= normal <= hard:
        raise ValidationFailed(
            "The normal limit must be at least 1 and not above the hard limit",
            code="academic.section_limits",
        )
    if hard > settings.section_hard_limit:
        raise ValidationFailed(
            f"The hard limit can't be above the school's {settings.section_hard_limit}",
            code="academic.section_limits",
        )


async def add_section(
    db: AsyncSession,
    year: AcademicYear,
    cls: SchoolClass,
    values: dict[str, Any],
    settings: AcademicSettings,
    actor_id: uuid.UUID | None,
) -> Section:
    require_open(year)
    normal = values.pop("normal_limit", None) or settings.section_normal_limit
    hard = values.pop("hard_limit", None) or settings.section_hard_limit
    check_limits(normal, hard, settings)
    if values.get("stream_id") is not None:
        stream = await db.get(Stream, values["stream_id"])
        if stream is None or stream.school_id != cls.school_id:
            raise ValidationFailed("Unknown stream", code="academic.stream_unknown")
        if cls.grade_level not in ("11", "12"):
            raise ValidationFailed(
                "Streams are for classes 11 and 12", code="academic.stream_grade"
            )
    display = values.pop("display_name", None) or {
        lang: f"{n} {values['name']}" for lang, n in (cls.name or {}).items()
    }
    row = Section(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        class_id=cls.id,
        normal_limit=normal,
        hard_limit=hard,
        display_name=display,
        created_by=actor_id,
        **values,
    )
    db.add(row)
    await _flush_unique(
        db, "This class already has a section with that name", "academic.section_exists"
    )
    await bump(year.id)
    await emit(db, "academic.section.opened", {"section_id": str(row.id)})
    await audit(
        db,
        "academic.section.created",
        target_type="section",
        target_id=row.id,
        changes={
            "class_id": str(cls.id),
            "name": row.name,
            "normal_limit": normal,
            "hard_limit": hard,
        },
    )
    return row


async def preset(
    db: AsyncSession,
    year: AcademicYear,
    grades: list[str],
    sections: int,
    letters: str,
    settings: AcademicSettings,
    naming: str | None,
    board: str,
    actor_id: uuid.UUID | None,
) -> dict[str, int]:
    """Create the listed classes with `sections` sections each; existing ones are kept."""
    require_open(year)
    existing = {
        c.grade_level: c
        for c in (
            await db.execute(
                select(SchoolClass).where(
                    SchoolClass.year_id == year.id, SchoolClass.board == board
                )
            )
        ).scalars()
    }
    made_classes = made_sections = 0
    for grade in grades:
        if grade.startswith("pp") and not settings.use_pre_primary:
            continue
        cls = existing.get(grade)
        if cls is None:
            cls = await add_class(
                db,
                year,
                grade,
                class_name(grade, naming or settings.class_naming, settings.pre_primary_names),
                board,
                actor_id,
            )
            made_classes += 1
        have = set(
            (await db.execute(select(Section.name).where(Section.class_id == cls.id))).scalars()
        )
        for letter in letters[:sections]:
            if letter not in have:
                await add_section(db, year, cls, {"name": letter}, settings, actor_id)
                made_sections += 1
    return {"classes": made_classes, "sections": made_sections}


async def change(
    db: AsyncSession,
    year: AcademicYear,
    row: Any,
    changes: dict[str, Any],
    action: str,
    target_type: str,
) -> Any:
    require_open(year)
    diff = {}
    for k, v in changes.items():
        before = getattr(row, k)
        if before != v:
            diff[k] = {
                "before": str(before) if isinstance(before, uuid.UUID) else before,
                "after": str(v) if isinstance(v, uuid.UUID) else v,
            }
            setattr(row, k, v)
    await _flush_unique(db, "That name is already used", "academic.name_taken")
    if diff:
        await bump(year.id)
        if isinstance(row, Section) and "status" in diff:
            await emit(
                db,
                f"academic.section.{'closed' if row.status == 'closed' else 'opened'}",
                {"section_id": str(row.id)},
            )
        await audit(db, action, target_type=target_type, target_id=row.id, changes=diff)
    return row


async def remove(
    db: AsyncSession, year: AcademicYear, row: Any, action: str, target_type: str
) -> None:
    """Only in a year still in planning; in the active year, close it instead."""
    require_open(year)
    if year.status != "planning":
        raise Conflict(
            "In the active year, close it instead of deleting it", code="academic.close_instead"
        )
    # Pupils placed in it (from a promotion, an admission or an import) must be moved
    # first; anything else still pointing at it (timetable, registers, marks) keeps it too.
    column = "class_id" if isinstance(row, SchoolClass) else "section_id"
    pupils = (
        await db.execute(
            text(f"SELECT count(*) FROM enrolment WHERE {column} = :id"),  # noqa: S608
            {"id": row.id},
        )
    ).scalar_one()
    if pupils:
        raise Conflict(
            f"{pupils} pupil{'s have' if pupils != 1 else ' has'} a place here. Move them to "
            "another section first, or close it instead.",
            code="academic.in_use",
            details={"enrolments": pupils},
        )
    row_id = row.id
    try:
        async with db.begin_nested():
            await db.delete(row)
            await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "It is still used by a timetable, register, marks or fees; close it instead",
            code="academic.in_use",
        ) from exc
    await bump(year.id)
    await audit(db, action, target_type=target_type, target_id=row_id)


def _class_out(c: SchoolClass) -> dict[str, Any]:
    return {
        "id": str(c.id),
        "grade_level": c.grade_level,
        "name": c.name,
        "board": c.board,
        "position": c.position,
        "status": c.status,
    }


def section_out(s: Section) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "class_id": str(s.class_id),
        "name": s.name,
        "display_name": s.display_name,
        "normal_limit": s.normal_limit,
        "hard_limit": s.hard_limit,
        "stream_id": str(s.stream_id) if s.stream_id else None,
        "medium": s.medium,
        "room": s.room,
        "status": s.status,
        "custom": s.custom,
    }


async def tree(db: AsyncSession, year: AcademicYear) -> tuple[dict[str, Any], str]:
    """The year's whole structure and its ETag, cached until the next change."""
    ver = await version(year.id)
    etag = f'"{year.id}-{ver}"'
    r = get_redis()
    key = f"structure:{year.id}:{ver}"
    cached = await r.get(key)
    if cached:
        data: dict[str, Any] = json.loads(cached)
        return data, etag
    classes = list(
        (
            await db.execute(
                select(SchoolClass)
                .where(SchoolClass.year_id == year.id)
                .order_by(SchoolClass.position, SchoolClass.board)
            )
        ).scalars()
    )
    sections = list(
        (
            await db.execute(
                select(Section).where(Section.year_id == year.id).order_by(Section.name)
            )
        ).scalars()
    )
    by_class: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for s in sections:
        by_class.setdefault(s.class_id, []).append(section_out(s))
    streams = (
        await db.execute(
            select(Stream).where(Stream.school_id == year.school_id).order_by(Stream.code)
        )
    ).scalars()
    houses = (await db.execute(select(House).where(House.school_id == year.school_id))).scalars()
    data = {
        "year": {
            "id": str(year.id),
            "name": year.name,
            "status": year.status,
            "school_id": str(year.school_id),
        },
        "classes": [{**_class_out(c), "sections": by_class.get(c.id, [])} for c in classes],
        "streams": [
            {"id": str(s.id), "code": s.code, "name": s.name, "status": s.status} for s in streams
        ],
        "houses": [
            {"id": str(h.id), "name": h.name, "colour": h.colour, "status": h.status}
            for h in houses
        ],
    }
    await r.set(key, json.dumps(data), ex=CACHE_TTL)
    return data, etag


async def bump_school(db: AsyncSession, school_id: uuid.UUID) -> None:
    """Streams and houses belong to the school, so every year's tree changes."""
    for y in (
        await db.execute(select(AcademicYear.id).where(AcademicYear.school_id == school_id))
    ).scalars():
        await bump(y)
