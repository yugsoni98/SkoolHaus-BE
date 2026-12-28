"""/api/v1/academic: years, terms, calendar, classes, sections, subjects and teachers."""

import uuid
from datetime import date

from fastapi import APIRouter
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.modules.academic import calendar, years
from app.modules.academic.models import AcademicTerm, AcademicYear
from app.modules.academic.schemas import (
    EntryIn,
    EntryOut,
    EntryPatch,
    GradeLevelOut,
    ImportIn,
    TermIn,
    TermOut,
    TermPatch,
    YearIn,
    YearOut,
    YearPatch,
)
from app.modules.academic.scope import check_school
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require, self_only
from app.modules.identity.schemas import OkOut
from app.modules.platform.models import GradeLevel

router = APIRouter()


@router.get("/grade-levels", response_model=list[GradeLevelOut], dependencies=[self_only()])
async def grade_levels(db: TenantDB) -> list[GradeLevelOut]:
    rows = (await db.execute(select(GradeLevel).order_by(GradeLevel.position))).scalars()
    return [
        GradeLevelOut(code=g.code, position=g.position, stage=g.stage, default_name=g.default_name)
        for g in rows
    ]


async def _year_out(db: TenantDB, year: AcademicYear) -> YearOut:
    out = YearOut.model_validate(year)
    out.terms = [TermOut.model_validate(t) for t in await years.terms(db, year.id)]
    return out


async def _year(db: TenantDB, actor: CurrentActor, year_id: uuid.UUID, code: str) -> AcademicYear:
    year = await years.get_year(db, year_id)
    check_school(actor, code, year.school_id)
    return year


@router.get("/years", response_model=list[YearOut], dependencies=[require("academic.year.read")])
async def list_years(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> list[YearOut]:
    check_school(actor, "academic.year.read", school_id)
    rows = (
        await db.execute(
            select(AcademicYear)
            .where(AcademicYear.school_id == school_id)
            .order_by(AcademicYear.start_date.desc())
        )
    ).scalars()
    return [await _year_out(db, y) for y in rows]


@router.post(
    "/years",
    response_model=YearOut,
    status_code=201,
    dependencies=[require("academic.year.manage")],
)
async def create_year(body: YearIn, actor: CurrentActor, db: TenantDB) -> YearOut:
    not_during_support(actor)
    check_school(actor, "academic.year.manage", body.school_id)
    year = await years.create_year(
        db,
        body.school_id,
        start=body.start_date,
        end=body.end_date,
        name=body.name,
        board=body.board,
        with_terms=body.with_terms,
        early_start_reason=body.early_start_reason,
        actor_id=actor.account_id,
    )
    return await _year_out(db, year)


@router.get(
    "/years/{year_id}", response_model=YearOut, dependencies=[require("academic.year.read")]
)
async def get_year(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> YearOut:
    return await _year_out(db, await _year(db, actor, year_id, "academic.year.read"))


@router.patch(
    "/years/{year_id}", response_model=YearOut, dependencies=[require("academic.year.manage")]
)
async def patch_year(
    year_id: uuid.UUID, body: YearPatch, actor: CurrentActor, db: TenantDB
) -> YearOut:
    not_during_support(actor)
    year = await _year(db, actor, year_id, "academic.year.manage")
    await years.change_year(db, year, body.name, body.start_date, body.end_date)
    return await _year_out(db, year)


@router.post(
    "/years/{year_id}/activate",
    response_model=YearOut,
    dependencies=[require("academic.year.manage")],
)
async def activate_year(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> YearOut:
    not_during_support(actor)
    year = await _year(db, actor, year_id, "academic.year.manage")
    await years.activate(db, year)
    return await _year_out(db, year)


@router.get(
    "/years/{year_id}/terms",
    response_model=list[TermOut],
    dependencies=[require("academic.year.read")],
)
async def list_terms(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> list[TermOut]:
    year = await _year(db, actor, year_id, "academic.year.read")
    return [TermOut.model_validate(t) for t in await years.terms(db, year.id)]


@router.post(
    "/years/{year_id}/terms",
    response_model=TermOut,
    status_code=201,
    dependencies=[require("academic.year.manage")],
)
async def add_term(year_id: uuid.UUID, body: TermIn, actor: CurrentActor, db: TenantDB) -> TermOut:
    not_during_support(actor)
    year = await _year(db, actor, year_id, "academic.year.manage")
    term = await years.add_term(db, year, body.name, body.kind, body.start_date, body.end_date)
    return TermOut.model_validate(term)


async def _term(db: TenantDB, year: AcademicYear, term_id: uuid.UUID) -> AcademicTerm:
    term = await db.get(AcademicTerm, term_id)
    if term is None or term.year_id != year.id:
        raise NotFound(code="academic.term_not_found")
    return term


@router.patch(
    "/years/{year_id}/terms/{term_id}",
    response_model=TermOut,
    dependencies=[require("academic.year.manage")],
)
async def patch_term(
    year_id: uuid.UUID, term_id: uuid.UUID, body: TermPatch, actor: CurrentActor, db: TenantDB
) -> TermOut:
    not_during_support(actor)
    year = await _year(db, actor, year_id, "academic.year.manage")
    term = await _term(db, year, term_id)
    changed = await years.change_term(db, year, term, body.model_dump(exclude_unset=True))
    return TermOut.model_validate(changed)


@router.delete(
    "/years/{year_id}/terms/{term_id}",
    response_model=OkOut,
    dependencies=[require("academic.year.manage")],
)
async def delete_term(
    year_id: uuid.UUID, term_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> OkOut:
    not_during_support(actor)
    year = await _year(db, actor, year_id, "academic.year.manage")
    await years.delete_term(db, year, await _term(db, year, term_id))
    return OkOut()


# Calendar -----------------------------------------------------------------------------


def _calendar_read(actor: Actor, school_id: uuid.UUID) -> None:
    """Calendar holidays are readable by guardians and students (own scope) for now; B3
    narrows that to the schools of their own children."""
    scope = actor.scope_for("academic.calendar.read")
    if not (scope.covers_school(school_id) or scope.own):
        raise NotFound(code="record.not_found")


@router.get(
    "/calendar/entries",
    response_model=list[EntryOut],
    dependencies=[require("academic.calendar.read")],
)
async def list_entries(
    year_id: uuid.UUID, actor: CurrentActor, db: TenantDB, kind: str | None = None
) -> list[EntryOut]:
    year = await years.get_year(db, year_id)
    _calendar_read(actor, year.school_id)
    rows = await calendar.entries_between(db, year.id, year.start_date, year.end_date)
    return [EntryOut.model_validate(e) for e in rows if kind is None or e.kind == kind]


def _entry_values(body: EntryIn) -> dict[str, object]:
    values = body.model_dump(exclude={"year_id"})
    values["end_date"] = body.end_date or body.start_date
    values["class_ids"] = [str(c) for c in body.class_ids]
    values["section_ids"] = [str(s) for s in body.section_ids]
    return values


@router.post(
    "/calendar/entries",
    response_model=EntryOut,
    status_code=201,
    dependencies=[require("academic.calendar.manage")],
)
async def add_entry(body: EntryIn, actor: CurrentActor, db: TenantDB) -> EntryOut:
    not_during_support(actor)
    year = await _year(db, actor, body.year_id, "academic.calendar.manage")
    entry = await calendar.add_entry(db, year, _entry_values(body), actor.account_id)
    return EntryOut.model_validate(entry)


@router.patch(
    "/calendar/entries/{entry_id}",
    response_model=EntryOut,
    dependencies=[require("academic.calendar.manage")],
)
async def patch_entry(
    entry_id: uuid.UUID, body: EntryPatch, actor: CurrentActor, db: TenantDB
) -> EntryOut:
    not_during_support(actor)
    entry = await calendar.get_entry(db, entry_id)
    year = await _year(db, actor, entry.year_id, "academic.calendar.manage")
    changes = body.model_dump(exclude_unset=True)
    for k in ("class_ids", "section_ids"):
        if k in changes:
            changes[k] = [str(x) for x in changes[k] or []]
    return EntryOut.model_validate(await calendar.change_entry(db, year, entry, changes))


@router.delete(
    "/calendar/entries/{entry_id}",
    response_model=OkOut,
    dependencies=[require("academic.calendar.manage")],
)
async def delete_entry(entry_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> OkOut:
    not_during_support(actor)
    entry = await calendar.get_entry(db, entry_id)
    year = await _year(db, actor, entry.year_id, "academic.calendar.manage")
    await calendar.delete_entry(db, year, entry)
    return OkOut()


@router.get("/calendar/suggestions", dependencies=[require("academic.calendar.manage")])
async def entry_suggestions(
    year_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, list[dict[str, object]]]:
    year = await _year(db, actor, year_id, "academic.calendar.manage")
    return {"items": await calendar.suggestions(db, year)}


@router.post("/calendar/import", dependencies=[require("academic.calendar.manage")])
async def import_entries(body: ImportIn, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    """All rows or none: with errors nothing is saved, and every bad line is listed."""
    not_during_support(actor)
    year = await _year(db, actor, body.year_id, "academic.calendar.manage")
    good, errors = calendar.parse_import(body.csv, year)
    saved = 0
    if not errors and not body.dry_run:
        for values in good:
            await calendar.add_entry(db, year, values, actor.account_id)
            saved += 1
    return {
        "rows": len(good) + len(errors),
        "valid": len(good),
        "errors": errors,
        "saved": saved,
        "dry_run": body.dry_run,
    }


@router.get("/calendar/days", dependencies=[require("academic.calendar.read")])
async def calendar_days(
    year_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    start: date | None = None,
    end: date | None = None,
    class_id: uuid.UUID | None = None,
    section_id: uuid.UUID | None = None,
) -> dict[str, object]:
    year = await years.get_year(db, year_id)
    _calendar_read(actor, year.school_id)
    target = await calendar.target_for(db, class_id, section_id)
    items = await calendar.days(db, year, start or year.start_date, end or year.end_date, target)
    return {"items": items, "working_days": sum(1 for d in items if d["working"])}
