"""/api/v1/academic: years, terms, calendar, classes, sections, subjects and teachers."""

import uuid

from fastapi import APIRouter
from sqlalchemy import select

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.modules.academic import years
from app.modules.academic.models import AcademicTerm, AcademicYear
from app.modules.academic.schemas import (
    GradeLevelOut,
    TermIn,
    TermOut,
    TermPatch,
    YearIn,
    YearOut,
    YearPatch,
)
from app.modules.academic.scope import check_school
from app.modules.access.actor import CurrentActor, not_during_support, require, self_only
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
