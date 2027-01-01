"""/api/v1/academic: years, terms, calendar, classes, sections, subjects and teachers."""

import uuid
from datetime import date

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.db.ids import uuid7
from app.core.http.deps import TenantDB
from app.core.http.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.modules.academic import (
    calendar,
    rollover,
    structure,
    subjects,
    teaching,
    visibility,
    years,
)
from app.modules.academic import jobs as academic_jobs
from app.modules.academic.models import (
    AcademicTerm,
    AcademicYear,
    House,
    PromotionMap,
    SchoolClass,
    Section,
    Stream,
    TeachingAssignment,
)
from app.modules.academic.schemas import (
    AssignmentIn,
    AssignmentPatch,
    ClassIn,
    ClassPatch,
    EntryIn,
    EntryOut,
    EntryPatch,
    GradeLevelOut,
    HouseIn,
    ImportIn,
    NamedPatch,
    PlanIn,
    PresetIn,
    RolloverIn,
    SectionIn,
    SectionPatch,
    StreamIn,
    SubjectIn,
    SubjectPatch,
    SubjectPresetIn,
    TermIn,
    TermOut,
    TermPatch,
    YearIn,
    YearOut,
    YearPatch,
)
from app.modules.academic.scope import check_school, own_schools
from app.modules.academic.settings import AcademicSettings
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require, self_only
from app.modules.audit.writer import audit
from app.modules.identity.schemas import OkOut
from app.modules.platform import custom_fields, settings_store
from app.modules.platform.lists import GRADE_CODES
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


async def _calendar_read(db: TenantDB, actor: Actor, school_id: uuid.UUID) -> None:
    """Staff read their schools' calendars; guardians and students (own scope) only the
    schools their own records are in."""
    scope = actor.scope_for("academic.calendar.read")
    if scope.touches_school(school_id):
        return
    if scope.own and school_id in await own_schools(db, actor.account_id):
        return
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
    await _calendar_read(db, actor, year.school_id)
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
async def import_entries(
    body: ImportIn,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    background: bool = False,
) -> dict[str, object]:
    """All rows or none: with errors nothing is saved, and every bad line is listed. With
    background=true a job checks or saves the file (202) and answers the same."""
    not_during_support(actor)
    year = await _year(db, actor, body.year_id, "academic.calendar.manage")
    if background:
        from app.core.jobs import files as job_files
        from app.modules.access import job_actor

        upload = await job_files.keep_upload(
            db,
            actor.org_id,
            year.school_id,
            body.csv.encode("utf-8"),
            "calendar-import.csv",
            actor.account_id,
        )
        params = {"year_id": str(year.id), "dry_run": body.dry_run, **upload}
        return await job_actor.start(
            db, actor, response, academic_jobs.CALENDAR_IMPORT, params, year.school_id
        )
    return await academic_jobs.calendar_import(db, year, body.csv, body.dry_run, actor.account_id)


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
    await _calendar_read(db, actor, year.school_id)
    target = await calendar.target_for(db, class_id, section_id)
    items = await calendar.days(db, year, start or year.start_date, end or year.end_date, target)
    return {"items": items, "working_days": sum(1 for d in items if d["working"])}


# Classes, sections, streams and houses ------------------------------------------------

STRUCT_R, STRUCT_W = "academic.structure.read", "academic.structure.manage"


async def _settings(
    request: Request, db: TenantDB, actor: Actor, school_id: uuid.UUID
) -> AcademicSettings:
    s: AcademicSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, school_id, "academic"
    )
    return s


@router.get("/classes", dependencies=[require(STRUCT_R)])
async def list_classes(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    year = await _year(db, actor, year_id, STRUCT_R)
    data, _ = await structure.tree(db, year)
    return {"items": await visibility.filter_classes(db, actor, STRUCT_R, year, data["classes"])}


@router.post("/classes", status_code=201, dependencies=[require(STRUCT_W)])
async def add_class(
    body: ClassIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    year = await _year(db, actor, body.year_id, STRUCT_W)
    s = await _settings(request, db, actor, year.school_id)
    name = (
        body.name or structure.class_name(body.grade_level, s.class_naming, s.pre_primary_names)
        if body.grade_level in GRADE_CODES
        else {"en": body.grade_level}
    )
    row = await structure.add_class(db, year, body.grade_level, name, body.board, actor.account_id)
    return structure._class_out(row)


@router.post("/classes/preset", dependencies=[require(STRUCT_W)])
async def class_preset(
    body: PresetIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    year = await _year(db, actor, body.year_id, STRUCT_W)
    if body.from_grade not in GRADE_CODES or body.to_grade not in GRADE_CODES:
        raise ValidationFailed("Unknown grade level", code="academic.grade_unknown")
    lo, hi = GRADE_CODES.index(body.from_grade), GRADE_CODES.index(body.to_grade)
    if hi < lo:
        raise ValidationFailed("from_grade must come before to_grade", code="academic.grade_order")
    made = await structure.preset(
        db,
        year,
        list(GRADE_CODES[lo : hi + 1]),
        body.sections,
        body.letters,
        await _settings(request, db, actor, year.school_id),
        body.naming,
        body.board,
        actor.account_id,
    )
    return {"created": made}


@router.patch("/classes/{class_id}", dependencies=[require(STRUCT_W)])
async def patch_class(
    class_id: uuid.UUID, body: ClassPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    cls = await structure.get_class(db, class_id)
    year = await _year(db, actor, cls.year_id, STRUCT_W)
    await structure.change(
        db, year, cls, body.model_dump(exclude_unset=True), "academic.class.changed", "school_class"
    )
    return structure._class_out(cls)


@router.delete("/classes/{class_id}", response_model=OkOut, dependencies=[require(STRUCT_W)])
async def delete_class(class_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> OkOut:
    not_during_support(actor)
    cls = await structure.get_class(db, class_id)
    year = await _year(db, actor, cls.year_id, STRUCT_W)
    await structure.remove(db, year, cls, "academic.class.deleted", "school_class")
    return OkOut()


@router.get("/sections", dependencies=[require(STRUCT_R)])
async def list_sections(
    year_id: uuid.UUID, actor: CurrentActor, db: TenantDB, class_id: uuid.UUID | None = None
) -> dict[str, object]:
    year = await _year(db, actor, year_id, STRUCT_R)
    data, _ = await structure.tree(db, year)
    classes = await visibility.filter_classes(db, actor, STRUCT_R, year, data["classes"])
    items = [
        s for c in classes if class_id is None or c["id"] == str(class_id) for s in c["sections"]
    ]
    return {"items": items}


async def _section_custom(
    db: TenantDB, values: dict[str, object] | None, current: dict[str, object]
) -> dict[str, object]:
    defs = await custom_fields.definitions(db, "section")
    return custom_fields.validate_values(defs, values or {}, current)


@router.post("/sections", status_code=201, dependencies=[require(STRUCT_W)])
async def add_section(
    body: SectionIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    cls = await structure.get_class(db, body.class_id)
    year = await _year(db, actor, cls.year_id, STRUCT_W)
    values = body.model_dump(exclude={"class_id", "custom"})
    values["custom"] = await _section_custom(db, body.custom, {})
    row = await structure.add_section(
        db, year, cls, values, await _settings(request, db, actor, year.school_id), actor.account_id
    )
    return structure.section_out(row)


@router.patch("/sections/{section_id}", dependencies=[require(STRUCT_W)])
async def patch_section(
    section_id: uuid.UUID, body: SectionPatch, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    sec = await structure.get_section(db, section_id)
    year = await _year(db, actor, sec.year_id, STRUCT_W)
    changes = body.model_dump(exclude_unset=True)
    if "custom" in changes:
        changes["custom"] = await _section_custom(db, body.custom, sec.custom)
    if "normal_limit" in changes or "hard_limit" in changes:
        structure.check_limits(
            changes.get("normal_limit", sec.normal_limit),
            changes.get("hard_limit", sec.hard_limit),
            await _settings(request, db, actor, year.school_id),
        )
    await structure.change(db, year, sec, changes, "academic.section.changed", "section")
    return structure.section_out(sec)


@router.delete("/sections/{section_id}", response_model=OkOut, dependencies=[require(STRUCT_W)])
async def delete_section(section_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> OkOut:
    not_during_support(actor)
    sec = await structure.get_section(db, section_id)
    year = await _year(db, actor, sec.year_id, STRUCT_W)
    await structure.remove(db, year, sec, "academic.section.deleted", "section")
    return OkOut()


@router.get("/structure", dependencies=[require(STRUCT_R)])
async def get_structure(
    year_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> Response:
    """The whole tree in one call. Send If-None-Match with the last ETag to get 304."""
    year = await _year(db, actor, year_id, STRUCT_R)
    data, etag = await structure.tree(db, year)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    data = {
        **data,
        "classes": await visibility.filter_classes(db, actor, STRUCT_R, year, data["classes"]),
    }
    return JSONResponse(data, headers={"ETag": etag, "Cache-Control": "private, no-cache"})


def _named_out(row: Stream | House) -> dict[str, object]:
    out: dict[str, object] = {
        "id": str(row.id),
        "school_id": str(row.school_id),
        "name": row.name,
        "status": row.status,
    }
    if isinstance(row, Stream):
        out["code"] = row.code
    else:
        out["colour"] = row.colour
    return out


@router.get("/streams", dependencies=[require(STRUCT_R)])
async def list_streams(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    check_school(actor, STRUCT_R, school_id)
    rows = (
        await db.execute(select(Stream).where(Stream.school_id == school_id).order_by(Stream.code))
    ).scalars()
    return {"items": [_named_out(r) for r in rows]}


@router.post("/streams", status_code=201, dependencies=[require(STRUCT_W)])
async def add_stream(body: StreamIn, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    not_during_support(actor)
    check_school(actor, STRUCT_W, body.school_id)
    row = Stream(
        id=uuid7(),
        org_id=actor.org_id,
        school_id=body.school_id,
        code=body.code,
        name=body.name,
        created_by=actor.account_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict("A stream with this code exists", code="academic.stream_exists") from exc
    await structure.bump_school(db, body.school_id)
    await audit(
        db,
        "academic.stream.created",
        target_type="stream",
        target_id=row.id,
        changes={"code": body.code, "name": body.name},
    )
    return _named_out(row)


@router.get("/houses", dependencies=[require(STRUCT_R)])
async def list_houses(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    check_school(actor, STRUCT_R, school_id)
    rows = (await db.execute(select(House).where(House.school_id == school_id))).scalars()
    return {"items": [_named_out(r) for r in rows]}


@router.post("/houses", status_code=201, dependencies=[require(STRUCT_W)])
async def add_house(body: HouseIn, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    not_during_support(actor)
    check_school(actor, STRUCT_W, body.school_id)
    row = House(
        id=uuid7(),
        org_id=actor.org_id,
        school_id=body.school_id,
        name=body.name,
        colour=body.colour.upper() if body.colour else None,
        created_by=actor.account_id,
    )
    db.add(row)
    await db.flush()
    await structure.bump_school(db, body.school_id)
    await audit(
        db,
        "academic.house.created",
        target_type="house",
        target_id=row.id,
        changes={"name": body.name},
    )
    return _named_out(row)


async def _patch_named(
    db: TenantDB, actor: Actor, row: Stream | House | None, body: NamedPatch, kind: str
) -> dict[str, object]:
    if row is None:
        raise NotFound(code=f"academic.{kind}_not_found")
    check_school(actor, STRUCT_W, row.school_id)
    changes = body.model_dump(exclude_unset=True)
    if isinstance(row, Stream):
        changes.pop("colour", None)
    diff = {}
    for k, v in changes.items():
        if getattr(row, k) != v:
            diff[k] = {"before": getattr(row, k), "after": v}
            setattr(row, k, v)
    await db.flush()
    if diff:
        await structure.bump_school(db, row.school_id)
        await audit(
            db, f"academic.{kind}.changed", target_type=kind, target_id=row.id, changes=diff
        )
    return _named_out(row)


@router.patch("/streams/{stream_id}", dependencies=[require(STRUCT_W)])
async def patch_stream(
    stream_id: uuid.UUID, body: NamedPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    return await _patch_named(db, actor, await db.get(Stream, stream_id), body, "stream")


@router.patch("/houses/{house_id}", dependencies=[require(STRUCT_W)])
async def patch_house(
    house_id: uuid.UUID, body: NamedPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    return await _patch_named(db, actor, await db.get(House, house_id), body, "house")


# Subjects and plans -------------------------------------------------------------------

SUBJ_R, SUBJ_W = "academic.subject.read", "academic.subject.manage"


@router.get("/subjects", dependencies=[require(SUBJ_R)])
async def list_subjects(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    check_school(actor, SUBJ_R, school_id)
    return {
        "items": [subjects.subject_out(s) for s in await subjects.school_subjects(db, school_id)]
    }


@router.post("/subjects", status_code=201, dependencies=[require(SUBJ_W)])
async def add_subject(body: SubjectIn, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    not_during_support(actor)
    if body.school_id is None:
        if not actor.scope_for(SUBJ_W).org:
            raise Forbidden(
                "Shared subjects need organisation-wide access", code="access.scope_too_wide"
            )
    else:
        check_school(actor, SUBJ_W, body.school_id)
    row = await subjects.add_subject(
        db, actor.org_id, body.school_id, body.model_dump(exclude={"school_id"}), actor.account_id
    )
    return subjects.subject_out(row)


@router.patch("/subjects/{subject_id}", dependencies=[require(SUBJ_W)])
async def patch_subject(
    subject_id: uuid.UUID, body: SubjectPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    row = await subjects.get_subject(db, subject_id)
    if row.school_id is None:
        if not actor.scope_for(SUBJ_W).org:
            raise NotFound(code="academic.subject_not_found")
    else:
        check_school(actor, SUBJ_W, row.school_id)
    diff = {}
    for k, v in body.model_dump(exclude_unset=True).items():
        if getattr(row, k) != v:
            diff[k] = {"before": getattr(row, k), "after": v}
            setattr(row, k, v)
    await db.flush()
    if diff:
        await audit(
            db, "academic.subject.changed", target_type="subject", target_id=row.id, changes=diff
        )
    return subjects.subject_out(row)


@router.post("/subjects/preset", dependencies=[require(SUBJ_W)])
async def subject_preset(
    body: SubjectPresetIn, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    check_school(actor, SUBJ_W, body.school_id)
    board = body.board or await years.school_board(db, body.school_id) or "state"
    made = await subjects.preset_catalogue(
        db, actor.org_id, body.school_id, board, actor.account_id
    )
    return {"created": made}


async def _class(
    db: TenantDB, actor: Actor, class_id: uuid.UUID, code: str
) -> tuple[AcademicYear, SchoolClass]:
    cls = await structure.get_class(db, class_id)
    return await _year(db, actor, cls.year_id, code), cls


@router.get("/classes/{class_id}/plan", dependencies=[require(SUBJ_R)])
async def get_plan(class_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    _, cls = await _class(db, actor, class_id, SUBJ_R)
    await _own_class(db, actor, cls, SUBJ_R)
    return await subjects.plan(db, cls)


async def _own_class(db: TenantDB, actor: Actor, cls: SchoolClass, code: str) -> None:
    """A section-scoped reader sees a class only through a section they teach."""
    scope = actor.scope_for(code)
    if scope.covers_school(cls.school_id):
        return
    mine = (
        await db.execute(
            select(Section.id).where(Section.class_id == cls.id, Section.id.in_(scope.sections))
        )
    ).first()
    if mine is None:
        raise NotFound(code="record.not_found")


def _specs(body: PlanIn) -> tuple[list[subjects.GroupSpec], list[subjects.LineSpec]]:
    groups = [
        subjects.GroupSpec(g.key, g.name, g.min_choose, g.max_choose, g.weight_hint)
        for g in body.groups
    ]
    lines = [subjects.LineSpec(**ln.model_dump()) for ln in body.lines]
    return groups, lines


@router.put("/classes/{class_id}/plan", dependencies=[require(SUBJ_W)])
async def put_plan(
    class_id: uuid.UUID, body: PlanIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    year, cls = await _class(db, actor, class_id, SUBJ_W)
    groups, lines = _specs(body)
    problems = await subjects.save_plan(
        db,
        year,
        cls,
        groups,
        lines,
        await _settings(request, db, actor, cls.school_id),
        body.allow_problems,
    )
    return {**await subjects.plan(db, cls), "problems": problems}


@router.get("/classes/{class_id}/plan/check", dependencies=[require(SUBJ_R)])
async def check_plan(
    class_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    _, cls = await _class(db, actor, class_id, SUBJ_R)
    await _own_class(db, actor, cls, SUBJ_R)
    problems = await subjects.check_plan(
        db, cls, await _settings(request, db, actor, cls.school_id)
    )
    return {"ok": not problems, "problems": problems}


@router.post("/classes/{class_id}/plan/preset", dependencies=[require(SUBJ_W)])
async def plan_preset(
    class_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    year, cls = await _class(db, actor, class_id, SUBJ_W)
    groups, lines = subjects.preset_plan(
        cls.grade_level, await subjects.school_subjects(db, cls.school_id)
    )
    problems = await subjects.save_plan(
        db,
        year,
        cls,
        groups,
        lines,
        await _settings(request, db, actor, cls.school_id),
        allow_problems=True,
    )
    return {**await subjects.plan(db, cls), "problems": problems}


# Teaching assignments -----------------------------------------------------------------

ASSIGN_R, ASSIGN_W = "academic.assignment.read", "academic.assignment.manage"


@router.get("/teaching-assignments", dependencies=[require(ASSIGN_R)])
async def list_assignments(
    year_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    section_id: uuid.UUID | None = None,
    account_id: uuid.UUID | None = None,
    current_only: bool = False,
) -> dict[str, object]:
    year = await _year(db, actor, year_id, ASSIGN_R)
    stmt = select(TeachingAssignment).where(TeachingAssignment.year_id == year.id)
    if section_id:
        stmt = stmt.where(TeachingAssignment.section_id == section_id)
    if account_id:
        stmt = stmt.where(TeachingAssignment.account_id == account_id)
    rows = (await db.execute(stmt.order_by(TeachingAssignment.valid_from))).scalars().all()
    scope = actor.scope_for(ASSIGN_R)
    items = [teaching.out(r) for r in rows if scope.covers_section(year.school_id, r.section_id)]
    if current_only:
        items = [i for i in items if i["current"]]
    return {"items": items}


@router.post("/teaching-assignments", status_code=201, dependencies=[require(ASSIGN_W)])
async def add_assignment(
    body: AssignmentIn, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    section = await structure.get_section(db, body.section_id)
    year = await _year(db, actor, section.year_id, ASSIGN_W)
    row = await teaching.assign(
        db,
        year,
        section,
        body.account_id,
        body.subject_id,
        body.kind,
        body.valid_from,
        actor.account_id,
    )
    return teaching.out(row)


@router.patch("/teaching-assignments/{assignment_id}", dependencies=[require(ASSIGN_W)])
async def end_assignment(
    assignment_id: uuid.UUID, body: AssignmentPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    row = await teaching.get(db, assignment_id)
    year = await _year(db, actor, row.year_id, ASSIGN_W)
    return teaching.out(await teaching.end(db, year, row, body.valid_until))


# Rollover -----------------------------------------------------------------------------


@router.post("/years/{year_id}/rollover", dependencies=[require("academic.year.manage")])
async def rollover_year(
    year_id: uuid.UUID, body: RolloverIn, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)
    year = await _year(db, actor, year_id, "academic.year.manage")
    summary = await rollover.rollover(
        db,
        year,
        rollover.Options(
            body.start_date,
            body.end_date,
            body.name,
            body.copy_teachers,
            set(body.skip_section_ids),
        ),
        body.dry_run,
        actor.account_id,
    )
    return summary.out()


@router.get("/years/{year_id}/promotion-map", dependencies=[require("academic.year.read")])
async def promotion_map(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    """For a new year: where each class of the year before moves by default."""
    year = await _year(db, actor, year_id, "academic.year.read")
    rows = (
        await db.execute(select(PromotionMap).where(PromotionMap.to_year_id == year.id))
    ).scalars()
    return {
        "items": [
            {
                "from_class_id": str(r.from_class_id),
                "to_class_id": str(r.to_class_id) if r.to_class_id else None,
                "leaves": r.leaves,
            }
            for r in rows
        ]
    }
