"""Subject catalogue, each class's subject plan, and the plan check driven by board rules."""

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.events.outbox import emit
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import (
    AcademicYear,
    ClassSubject,
    SchoolClass,
    Stream,
    Subject,
    SubjectGroup,
)
from app.modules.academic.settings import AcademicSettings
from app.modules.academic.structure import bump
from app.modules.academic.years import require_open, school_board
from app.modules.audit.writer import audit
from app.modules.platform.models import BoardRule, Language

COUNTED_KINDS = ("scholastic", "language", "skill")


async def language_flags(db: AsyncSession, code: str | None) -> bool:
    if code is None:
        return False
    lang = await db.get(Language, code)
    if lang is None:
        raise ValidationFailed("Unknown language", code="academic.language_unknown")
    return lang.indian


async def add_subject(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    values: dict[str, Any],
    actor_id: uuid.UUID | None,
) -> Subject:
    if values["kind"] == "language" and not values.get("language_code"):
        raise ValidationFailed(
            "A language subject names its language", code="academic.language_required"
        )
    if values["kind"] != "language":
        values["language_code"] = None
    row = Subject(
        id=uuid7(),
        org_id=org_id,
        school_id=school_id,
        created_by=actor_id,
        indian_language=await language_flags(db, values.get("language_code")),
        **values,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict("A subject with this code exists", code="academic.subject_exists") from exc
    await audit(
        db,
        "academic.subject.created",
        target_type="subject",
        target_id=row.id,
        changes={**values, "school_id": str(school_id) if school_id else None},
    )
    return row


def subject_out(s: Subject) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "school_id": str(s.school_id) if s.school_id else None,
        "code": s.code,
        "board_code": s.board_code,
        "name": s.name,
        "kind": s.kind,
        "language_code": s.language_code,
        "indian_language": s.indian_language,
        "status": s.status,
    }


async def school_subjects(db: AsyncSession, school_id: uuid.UUID) -> list[Subject]:
    """The school's own subjects and those shared across the organisation."""
    rows = await db.execute(
        select(Subject)
        .where((Subject.school_id == school_id) | (Subject.school_id.is_(None)))
        .order_by(Subject.code)
    )
    return list(rows.scalars())


# Presets ------------------------------------------------------------------------------

_COMMON = (
    ("ENG", {"en": "English", "hi": "अंग्रेज़ी"}, "language", "en"),
    ("HIN", {"en": "Hindi", "hi": "हिन्दी"}, "language", "hi"),
    ("SAN", {"en": "Sanskrit", "hi": "संस्कृत"}, "language", "sa"),
    ("MATH", {"en": "Mathematics", "hi": "गणित"}, "scholastic", None),
    ("EVS", {"en": "Environmental Studies", "hi": "पर्यावरण अध्ययन"}, "scholastic", None),
    ("SCI", {"en": "Science", "hi": "विज्ञान"}, "scholastic", None),
    ("SST", {"en": "Social Science", "hi": "सामाजिक विज्ञान"}, "scholastic", None),
    ("PHY", {"en": "Physics", "hi": "भौतिकी"}, "scholastic", None),
    ("CHEM", {"en": "Chemistry", "hi": "रसायन विज्ञान"}, "scholastic", None),
    ("BIO", {"en": "Biology", "hi": "जीव विज्ञान"}, "scholastic", None),
    ("CS", {"en": "Computer Science", "hi": "कंप्यूटर विज्ञान"}, "scholastic", None),
    ("ACC", {"en": "Accountancy", "hi": "लेखाशास्त्र"}, "scholastic", None),
    ("BST", {"en": "Business Studies", "hi": "व्यवसाय अध्ययन"}, "scholastic", None),
    ("ECO", {"en": "Economics", "hi": "अर्थशास्त्र"}, "scholastic", None),
    ("HIST", {"en": "History", "hi": "इतिहास"}, "scholastic", None),
    ("POL", {"en": "Political Science", "hi": "राजनीति विज्ञान"}, "scholastic", None),
    ("GEO", {"en": "Geography", "hi": "भूगोल"}, "scholastic", None),
    ("PE", {"en": "Physical Education", "hi": "शारीरिक शिक्षा"}, "co_scholastic", None),
    ("ART", {"en": "Art Education", "hi": "कला शिक्षा"}, "co_scholastic", None),
)
_CISCE = (
    ("HCV", {"en": "History and Civics"}, "scholastic", None),
    ("CMS", {"en": "Commercial Studies"}, "scholastic", None),
    ("CA", {"en": "Computer Applications"}, "scholastic", None),
    ("ENVS", {"en": "Environmental Science"}, "scholastic", None),
)


async def preset_catalogue(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    board: str,
    actor_id: uuid.UUID | None,
) -> int:
    """Names and kinds only; board subject codes are left for the school to enter."""
    have = {s.code for s in await school_subjects(db, school_id)}
    made = 0
    for code, name, kind, lang in _COMMON + (_CISCE if board == "cisce" else ()):
        if code not in have:
            await add_subject(
                db,
                org_id,
                school_id,
                {"code": code, "name": name, "kind": kind, "language_code": lang},
                actor_id,
            )
            made += 1
    return made


# Plans --------------------------------------------------------------------------------


@dataclass
class GroupSpec:
    key: str
    name: dict[str, str]
    min_choose: int
    max_choose: int
    weight_hint: dict[str, Any] | None = None


@dataclass
class LineSpec:
    subject_id: uuid.UUID
    requirement: str
    group_key: str | None = None
    language_slot: str | None = None
    periods_per_week: int = 0
    assessed: str = "marks"
    section_ids: list[uuid.UUID] = field(default_factory=list)
    stream_ids: list[uuid.UUID] = field(default_factory=list)


async def plan(db: AsyncSession, cls: SchoolClass) -> dict[str, Any]:
    groups = list(
        (
            await db.execute(
                select(SubjectGroup)
                .where(SubjectGroup.class_id == cls.id)
                .order_by(SubjectGroup.key)
            )
        ).scalars()
    )
    lines = list(
        (await db.execute(select(ClassSubject).where(ClassSubject.class_id == cls.id))).scalars()
    )
    keys = {g.id: g.key for g in groups}
    return {
        "class_id": str(cls.id),
        "groups": [
            {
                "key": g.key,
                "name": g.name,
                "min_choose": g.min_choose,
                "max_choose": g.max_choose,
                "weight_hint": g.weight_hint,
            }
            for g in groups
        ],
        "lines": [
            {
                "id": str(c.id),
                "subject_id": str(c.subject_id),
                "requirement": c.requirement,
                "group_key": keys.get(c.group_id) if c.group_id else None,
                "language_slot": c.language_slot,
                "periods_per_week": c.periods_per_week,
                "assessed": c.assessed,
                "section_ids": c.section_ids,
                "stream_ids": c.stream_ids,
            }
            for c in lines
        ],
    }


def _validate_shape(
    groups: list[GroupSpec],
    lines: list[LineSpec],
    subjects: dict[uuid.UUID, Subject],
    sections: set[uuid.UUID],
    streams: set[uuid.UUID],
) -> None:
    keys = [g.key for g in groups]
    if len(keys) != len(set(keys)):
        raise ValidationFailed("Group keys must be different", code="academic.plan_shape")
    seen: set[uuid.UUID] = set()
    for ln in lines:
        if ln.subject_id not in subjects:
            raise ValidationFailed(
                "A subject in the plan isn't in the school's catalogue",
                code="academic.plan_shape",
                details={"subject_id": str(ln.subject_id)},
            )
        if ln.subject_id in seen:
            raise ValidationFailed("A subject appears twice", code="academic.plan_shape")
        seen.add(ln.subject_id)
        if (ln.requirement == "elective") != (ln.group_key is not None):
            raise ValidationFailed(
                "Electives belong to a group and compulsory subjects don't",
                code="academic.plan_shape",
            )
        if ln.group_key is not None and ln.group_key not in keys:
            raise ValidationFailed(
                "Unknown group", code="academic.plan_shape", details={"group": ln.group_key}
            )
        if ln.language_slot and subjects[ln.subject_id].kind != "language":
            raise ValidationFailed(
                "Only languages take a language slot", code="academic.plan_shape"
            )
        if set(ln.section_ids) - sections or set(ln.stream_ids) - streams:
            raise ValidationFailed(
                "A section or stream isn't part of this class", code="academic.plan_shape"
            )
    for g in groups:
        size = sum(1 for ln in lines if ln.group_key == g.key)
        if not 0 <= g.min_choose <= g.max_choose <= max(size, 1):
            raise ValidationFailed(
                f"Group {g.key} offers {size} subjects, so its choices must "
                f"fit between 0 and {size}",
                code="academic.plan_shape",
            )


async def rules_for(
    db: AsyncSession, cls: SchoolClass, settings: AcademicSettings
) -> list[BoardRule]:
    board = cls.board or await school_board(db, cls.school_id) or ""
    rows = (await db.execute(select(BoardRule).where(BoardRule.board == board))).scalars()
    return [
        r
        for r in rows
        if cls.grade_level in r.grades and r.key not in settings.disabled_board_rules
    ]


def _check(
    rules: list[BoardRule],
    groups: list[GroupSpec],
    lines: list[LineSpec],
    subjects: dict[uuid.UUID, Subject],
    streams: list[Stream],
    grade: str,
) -> list[dict[str, Any]]:
    problems = []
    paths: list[tuple[str | None, list[LineSpec]]] = [(None, lines)]
    if grade in ("11", "12") and streams:
        paths = [
            (str(s.id), [ln for ln in lines if not ln.stream_ids or s.id in ln.stream_ids])
            for s in streams
        ]
    names = {str(s.id): s.name.get("en", s.code) for s in streams}
    for stream_id, path in paths:
        where = f" in the {names[stream_id]} stream" if stream_id else ""

        def counted(ln: LineSpec, pick: str) -> bool:
            s = subjects[ln.subject_id]
            if pick == "subject":
                return s.kind in COUNTED_KINDS
            if pick == "language":
                return s.kind == "language"
            return s.kind == "language" and s.indian_language

        def reach(pick: str, path: list[LineSpec] = path) -> tuple[int, int]:
            """(fewest, most) a student on this path takes of this kind."""
            fewest = most = sum(
                1 for ln in path if ln.requirement == "compulsory" and counted(ln, pick)
            )
            for g in groups:
                members = [ln for ln in path if ln.group_key == g.key]
                hits = sum(1 for ln in members if counted(ln, pick))
                others = len(members) - hits
                most += min(g.max_choose, hits)
                fewest += max(0, g.min_choose - others)
            return fewest, most

        for r in rules:
            n = int(r.params.get("n", 0))
            if r.kind in ("min_languages", "min_indian_languages", "min_subjects"):
                pick = {
                    "min_languages": "language",
                    "min_indian_languages": "indian",
                    "min_subjects": "subject",
                }[r.kind]
                fewest, most = reach(pick)
                what = {
                    "language": "languages",
                    "indian": "Indian languages",
                    "subject": "subjects",
                }[pick]
                if most < n:
                    problems.append(
                        {
                            "rule": r.key,
                            "stream_id": stream_id,
                            "message": f"{r.description}; this plan offers only {most} "
                            f"{what}{where}",
                        }
                    )
                elif fewest < n:
                    problems.append(
                        {
                            "rule": r.key,
                            "stream_id": stream_id,
                            "message": f"{r.description}; students could take only {fewest} "
                            f"{what}{where}; raise the group minimums",
                        }
                    )
            elif r.kind == "max_subjects":
                fewest, _ = reach("subject")
                if fewest > n:
                    problems.append(
                        {
                            "rule": r.key,
                            "stream_id": stream_id,
                            "message": f"{r.description}; students must take {fewest}{where}",
                        }
                    )
            elif r.kind == "requires_language":
                code = r.params.get("code")
                if not any(
                    ln.requirement == "compulsory" and subjects[ln.subject_id].language_code == code
                    for ln in path
                ):
                    problems.append(
                        {
                            "rule": r.key,
                            "stream_id": stream_id,
                            "message": f"{r.description}{where}",
                        }
                    )
    return problems


async def _context(
    db: AsyncSession, cls: SchoolClass
) -> tuple[dict[uuid.UUID, Subject], set[uuid.UUID], list[Stream]]:
    from app.modules.academic.models import Section

    subjects = {s.id: s for s in await school_subjects(db, cls.school_id)}
    sections = set(
        (await db.execute(select(Section.id).where(Section.class_id == cls.id))).scalars()
    )
    stream_ids = set(
        (
            await db.execute(
                select(Section.stream_id).where(
                    Section.class_id == cls.id, Section.stream_id.is_not(None)
                )
            )
        ).scalars()
    )
    streams = (
        list(
            (
                await db.execute(
                    select(Stream).where(Stream.id.in_(stream_ids)).order_by(Stream.code)
                )
            ).scalars()
        )
        if stream_ids
        else []
    )
    return subjects, sections, streams


async def check_plan(
    db: AsyncSession,
    cls: SchoolClass,
    settings: AcademicSettings,
    groups: list[GroupSpec] | None = None,
    lines: list[LineSpec] | None = None,
) -> list[dict[str, Any]]:
    subjects, _, streams = await _context(db, cls)
    if groups is None or lines is None:
        current = await plan(db, cls)
        groups = [
            GroupSpec(g["key"], g["name"], g["min_choose"], g["max_choose"])
            for g in current["groups"]
        ]
        lines = [
            LineSpec(
                uuid.UUID(ln["subject_id"]),
                ln["requirement"],
                ln["group_key"],
                ln["language_slot"],
                stream_ids=[uuid.UUID(x) for x in ln["stream_ids"]],
            )
            for ln in current["lines"]
        ]
    return _check(
        await rules_for(db, cls, settings), groups, lines, subjects, streams, cls.grade_level
    )


async def save_plan(
    db: AsyncSession,
    year: AcademicYear,
    cls: SchoolClass,
    groups: list[GroupSpec],
    lines: list[LineSpec],
    settings: AcademicSettings,
    allow_problems: bool,
) -> list[dict[str, Any]]:
    """Replace the class's plan. Board-rule problems refuse the save unless allow_problems,
    which keeps a draft and reports them."""
    require_open(year)
    subjects, sections, streams = await _context(db, cls)
    _validate_shape(groups, lines, subjects, sections, {s.id for s in streams})
    problems = _check(
        await rules_for(db, cls, settings), groups, lines, subjects, streams, cls.grade_level
    )
    if problems and not allow_problems:
        raise ValidationFailed(
            "The plan breaks board rules",
            code="academic.plan_rules",
            details={"problems": problems},
        )
    # Rows are changed in place, so pupils' elective choices for subjects still in the plan
    # survive an edit. Only subjects taken out of the plan lose their choices.
    old_groups = {
        g.key: g
        for g in (
            await db.execute(select(SubjectGroup).where(SubjectGroup.class_id == cls.id))
        ).scalars()
    }
    old_lines = {
        ln.subject_id: ln
        for ln in (
            await db.execute(select(ClassSubject).where(ClassSubject.class_id == cls.id))
        ).scalars()
    }
    group_ids = {}
    for g in groups:
        grow = old_groups.get(g.key)
        if grow is None:
            grow = SubjectGroup(
                id=uuid7(), org_id=cls.org_id, school_id=cls.school_id, class_id=cls.id, key=g.key
            )
            db.add(grow)
        grow.name, grow.min_choose, grow.max_choose = g.name, g.min_choose, g.max_choose
        grow.weight_hint = g.weight_hint
        group_ids[g.key] = grow.id
    await db.flush()
    for ln in lines:
        row = old_lines.pop(ln.subject_id, None)
        if row is None:
            row = ClassSubject(
                id=uuid7(),
                org_id=cls.org_id,
                school_id=cls.school_id,
                class_id=cls.id,
                subject_id=ln.subject_id,
            )
            db.add(row)
        row.requirement = ln.requirement
        row.group_id = group_ids.get(ln.group_key) if ln.group_key else None
        row.language_slot = ln.language_slot
        row.periods_per_week = ln.periods_per_week
        row.assessed = ln.assessed
        row.section_ids = [str(s) for s in ln.section_ids]
        row.stream_ids = [str(s) for s in ln.stream_ids]
    await db.flush()
    if old_lines:
        await db.execute(delete(ClassSubject).where(ClassSubject.id.in_(list(old_lines))))
    gone = [g.id for k, g in old_groups.items() if k not in group_ids]
    if gone:
        await db.execute(delete(SubjectGroup).where(SubjectGroup.id.in_(gone)))
    await db.flush()
    await bump(year.id)
    await emit(db, "academic.plan.changed", {"class_id": str(cls.id)})
    await audit(
        db,
        "academic.plan.saved",
        target_type="school_class",
        target_id=cls.id,
        changes={
            "groups": [g.key for g in groups],
            "subjects": len(lines),
            "problems": [p["rule"] for p in problems],
        },
    )
    return problems


async def get_subject(db: AsyncSession, subject_id: uuid.UUID) -> Subject:
    row = await db.get(Subject, subject_id)
    if row is None:
        raise NotFound(code="academic.subject_not_found")
    return row


def _by_code(subjects: list[Subject]) -> dict[str, uuid.UUID]:
    return {s.code: s.id for s in subjects}


def preset_plan(grade: str, subjects: list[Subject]) -> tuple[list[GroupSpec], list[LineSpec]]:
    """A starting plan for classes 1 to 10 from the preset catalogue."""
    ids = _by_code(subjects)

    def need(*codes: str) -> list[str]:
        return [c for c in codes if c not in ids]

    g = int(grade) if grade.isdigit() else 0
    if g == 0 or g > 10:
        raise ValidationFailed(
            "Presets cover classes 1 to 10; plan classes 11 and 12 by stream",
            code="academic.plan_preset_grade",
        )
    if g <= 5:
        core: tuple[str, ...] = ("ENG", "HIN", "MATH", "EVS") if g >= 3 else ("ENG", "HIN", "MATH")
        missing = need(*core)
        if missing:
            raise ValidationFailed(
                "Add the preset subjects first",
                code="academic.plan_preset_subjects",
                details={"missing": missing},
            )
        return [], [
            LineSpec(ids[c], "compulsory", language_slot={"ENG": "R1", "HIN": "R2"}.get(c))
            for c in core
        ]
    core = ("ENG", "HIN", "MATH", "SCI", "SST")
    missing = need(*core, "SAN")
    if missing:
        raise ValidationFailed(
            "Add the preset subjects first",
            code="academic.plan_preset_subjects",
            details={"missing": missing},
        )
    lines = [
        LineSpec(ids[c], "compulsory", language_slot={"ENG": "R1", "HIN": "R2"}.get(c))
        for c in core
    ]
    groups = []
    if g <= 9:
        groups.append(
            GroupSpec("third-language", {"en": "Third language", "hi": "तृतीय भाषा"}, 1, 1)
        )
        lines.append(LineSpec(ids["SAN"], "elective", "third-language", "R3"))
    return groups, lines
