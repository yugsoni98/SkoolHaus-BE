"""/api/v1/timetable: bell schedules, rooms, timetables, slots, generation, publishing and
substitutions."""

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.db.ids import uuid7
from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.core.jobs import service as jobs
from app.core.text import Clean
from app.modules.academic.models import AcademicYear, Section
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.audit.writer import audit
from app.modules.platform import settings_store
from app.modules.timetable import jobs as tt_jobs
from app.modules.timetable import service
from app.modules.timetable.models import BellSchedule, Room, Substitution, Timetable, TimetableSlot
from app.modules.timetable.settings import TimetableSettings

router = APIRouter()
READ, MANAGE = "timetable.read", "timetable.manage"
PUBLISH, SUB = "timetable.publish", "timetable.substitute"


def _school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    scope = actor.scope_for(code)
    # A school's timetable is readable by anyone who teaches part of it; changes need the school
    ok = scope.touches_school(school_id) if code == READ else scope.covers_school(school_id)
    if not ok:
        raise NotFound(code="record.not_found")


async def _year(db: TenantDB, actor: Actor, year_id: uuid.UUID, code: str) -> AcademicYear:
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    _school(actor, code, year.school_id)
    return year


async def _tt(db: TenantDB, actor: Actor, tt_id: uuid.UUID, code: str) -> Timetable:
    tt = await db.get(Timetable, tt_id)
    if tt is None:
        raise NotFound(code="record.not_found")
    _school(actor, code, tt.school_id)
    return tt


async def tt_settings(
    request: Request, db: TenantDB, actor: Actor, school_id: uuid.UUID
) -> TimetableSettings:
    s: TimetableSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, school_id, "timetable"
    )
    return s


# Bells and rooms ------------------------------------------------------------------------


class BellIn(BaseModel):
    year_id: uuid.UUID
    name: Annotated[str, Clean, Field(min_length=1, max_length=60)]
    days: list[int] = Field(default=[0, 1, 2, 3, 4, 5], max_length=7)
    periods: list[dict[str, Any]] = Field(min_length=1, max_length=24)
    is_default: bool = True
    # a shorter day, such as a Saturday half day, with its own bell times
    half_days: list[int] = Field(default=[], max_length=7)
    half_day_periods: list[dict[str, Any]] = Field(default=[], max_length=24)


class BellPatch(BaseModel):
    name: Annotated[str | None, Clean] = Field(default=None, min_length=1, max_length=60)
    half_days: list[int] = Field(default=[], max_length=7)
    half_day_periods: list[dict[str, Any]] = Field(default=[], max_length=24)


class RoomIn(BaseModel):
    school_id: uuid.UUID
    code: str = Field(min_length=1, max_length=20)
    name: Annotated[str, Clean, Field(min_length=1, max_length=80)]
    kind: Literal["classroom", "lab", "computer", "library", "hall", "ground"] = "classroom"
    capacity: int | None = Field(default=None, ge=1, le=2000)


def _bell_out(b: BellSchedule) -> dict[str, Any]:
    return {
        "id": str(b.id),
        "year_id": str(b.year_id),
        "name": b.name,
        "days": b.days,
        "periods": b.periods,
        "is_default": b.is_default,
        "half_days": b.half_days or [],
        "half_day_periods": b.half_day_periods or [],
    }


@router.post("/bell-schedules", status_code=201, dependencies=[require(MANAGE)])
async def add_bells(body: BellIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    from sqlalchemy import update

    not_during_support(actor)
    year = await _year(db, actor, body.year_id, MANAGE)
    periods = service.check_bells(body.days, body.periods)
    half_days, half = service.check_half_day(
        body.days, periods, body.half_days, body.half_day_periods
    )
    if body.is_default:
        await db.execute(
            update(BellSchedule).where(BellSchedule.year_id == year.id).values(is_default=False)
        )
    b = BellSchedule(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        name=body.name,
        days=sorted(body.days),
        periods=periods,
        is_default=body.is_default,
        half_days=half_days,
        half_day_periods=half,
        created_by=actor.account_id,
    )
    db.add(b)
    await db.flush()
    await audit(
        db,
        "timetable.bells.added",
        target_type="bell_schedule",
        target_id=b.id,
        school_id=b.school_id,
        changes={k: v for k, v in _bell_out(b).items() if k != "id"},
    )
    return _bell_out(b)


@router.patch("/bell-schedules/{bell_id}", dependencies=[require(MANAGE)])
async def edit_bells(
    bell_id: uuid.UUID, body: BellPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Rename a bell schedule or set its half day. The published timetable must still fit:
    a half day that would cut periods it uses is refused with those periods."""
    from app.core.http.errors import Conflict

    not_during_support(actor)
    b = await db.get(BellSchedule, bell_id)
    if b is None:
        raise NotFound(code="record.not_found")
    _school(actor, MANAGE, b.school_id)
    half_days, half = service.check_half_day(
        list(b.days), list(b.periods), body.half_days, body.half_day_periods
    )
    was = {"name": b.name, "half_days": b.half_days, "half_day_periods": b.half_day_periods}
    trial = BellSchedule(days=b.days, periods=b.periods, half_days=half_days, half_day_periods=half)
    cut = (
        await db.execute(
            select(TimetableSlot.day, TimetableSlot.period)
            .join(Timetable, Timetable.id == TimetableSlot.timetable_id)
            .where(Timetable.bell_schedule_id == b.id, Timetable.status == "published")
            .distinct()
        )
    ).all()
    lost = sorted({(d, p) for d, p in cut if p not in service.period_numbers(trial, d)})
    if lost:
        raise Conflict(
            "The published timetable uses periods this half day would cut",
            code="timetable.half_day_cuts",
            details={"periods": [{"day": d, "period": p} for d, p in lost]},
        )
    if body.name:
        b.name = body.name
    b.half_days, b.half_day_periods = half_days, half
    b.updated_by = actor.account_id
    await db.flush()
    await audit(
        db,
        "timetable.bells.changed",
        target_type="bell_schedule",
        target_id=b.id,
        school_id=b.school_id,
        changes={
            "from": was,
            "to": {"name": b.name, "half_days": half_days, "half_day_periods": half},
        },
    )
    return _bell_out(b)


@router.get("/bell-schedules", dependencies=[require(READ)])
async def list_bells(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    await _year(db, actor, year_id, READ)
    rows = await db.execute(select(BellSchedule).where(BellSchedule.year_id == year_id))
    return {"items": [_bell_out(b) for b in rows.scalars()]}


@router.post("/rooms", status_code=201, dependencies=[require(MANAGE)])
async def add_room(body: RoomIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    from app.core.http.errors import Conflict

    not_during_support(actor)
    _school(actor, MANAGE, body.school_id)
    dup = (
        await db.execute(
            select(Room.id).where(Room.school_id == body.school_id, Room.code == body.code)
        )
    ).first()
    if dup:
        raise Conflict("A room with this code exists", code="timetable.room_exists")
    r = Room(id=uuid7(), org_id=actor.org_id, created_by=actor.account_id, **body.model_dump())
    db.add(r)
    await db.flush()
    await audit(
        db,
        "timetable.room.added",
        target_type="room",
        target_id=r.id,
        school_id=r.school_id,
        changes=body.model_dump(mode="json"),
    )
    return {"id": str(r.id), **body.model_dump(mode="json")}


@router.get("/rooms", dependencies=[require(READ)])
async def list_rooms(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    _school(actor, READ, school_id)
    rows = await db.execute(select(Room).where(Room.school_id == school_id).order_by(Room.code))
    return {
        "items": [
            {
                "id": str(r.id),
                "code": r.code,
                "name": r.name,
                "kind": r.kind,
                "capacity": r.capacity,
                "active": r.active,
            }
            for r in rows.scalars()
        ]
    }


class RoomPatch(BaseModel):
    name: Annotated[str | None, Clean] = Field(default=None, min_length=1, max_length=80)
    kind: Literal["classroom", "lab", "computer", "library", "hall", "ground"] | None = None
    capacity: int | None = Field(default=None, ge=1, le=2000)
    active: bool | None = None


@router.patch("/rooms/{room_id}", dependencies=[require(MANAGE)])
async def edit_room(
    room_id: uuid.UUID, body: RoomPatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Change a room, or take it out of use. A room out of use keeps its past periods but
    can't be given new ones."""
    not_during_support(actor)
    r = await db.get(Room, room_id)
    if r is None:
        raise NotFound(code="record.not_found")
    _school(actor, MANAGE, r.school_id)
    data = body.model_dump(exclude_unset=True)
    was = {k: getattr(r, k) for k in data}
    for k, v in data.items():
        if v is not None or k == "capacity":
            setattr(r, k, v)
    r.updated_by = actor.account_id
    await db.flush()
    await audit(
        db,
        "timetable.room.changed",
        target_type="room",
        target_id=r.id,
        school_id=r.school_id,
        changes={k: {"from": was[k], "to": getattr(r, k)} for k in data if was[k] != getattr(r, k)},
    )
    return {
        "id": str(r.id),
        "code": r.code,
        "name": r.name,
        "kind": r.kind,
        "capacity": r.capacity,
        "active": r.active,
    }


# Timetables -----------------------------------------------------------------------------


class TimetableIn(BaseModel):
    year_id: uuid.UUID
    name: Annotated[str, Clean, Field(min_length=1, max_length=80)]
    bell_schedule_id: uuid.UUID | None = None


class SlotIn(BaseModel):
    section_id: uuid.UUID
    day: int = Field(ge=0, le=6)
    period: int = Field(ge=1, le=16)
    subject_id: uuid.UUID
    teacher_id: uuid.UUID | None = None
    room_id: uuid.UUID | None = None
    locked: bool = True


class SlotOut(BaseModel):
    section_id: uuid.UUID
    day: int = Field(ge=0, le=6)
    period: int = Field(ge=1, le=16)
    subject_id: uuid.UUID


@router.post("/timetables", status_code=201, dependencies=[require(MANAGE)])
async def add_timetable(body: TimetableIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    year = await _year(db, actor, body.year_id, MANAGE)
    bid = body.bell_schedule_id
    if bid is None:
        bid = (
            await db.execute(
                select(BellSchedule.id).where(
                    BellSchedule.year_id == year.id, BellSchedule.is_default.is_(True)
                )
            )
        ).scalar()
    bells = await db.get(BellSchedule, bid) if bid else None
    if bells is None or bells.year_id != year.id:
        raise NotFound("Add a bell schedule for this year first", code="timetable.no_bells")
    tt = Timetable(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        name=body.name,
        bell_schedule_id=bells.id,
        created_by=actor.account_id,
    )
    db.add(tt)
    await db.flush()
    await audit(
        db,
        "timetable.created",
        target_type="timetable",
        target_id=tt.id,
        school_id=tt.school_id,
        changes={"name": tt.name, "year_id": str(year.id), "bell_schedule_id": str(bells.id)},
    )
    return {
        "id": str(tt.id),
        "status": tt.status,
        "name": tt.name,
        "bell_schedule_id": str(bells.id),
    }


@router.get("/timetables", dependencies=[require(READ)])
async def list_timetables(year_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """The timetables of a year, newest first, so a screen can find the one to show."""
    year = await _year(db, actor, year_id, READ)
    rows = (
        await db.execute(
            select(Timetable)
            .where(Timetable.year_id == year.id)
            .order_by(Timetable.created_at.desc(), Timetable.id.desc())
        )
    ).scalars()
    return {
        "items": [
            {
                "id": str(t.id),
                "name": t.name,
                "status": t.status,
                "bell_schedule_id": str(t.bell_schedule_id),
                "based_on_id": str(t.based_on_id) if t.based_on_id else None,
                "generated_at": t.generated_at.isoformat() if t.generated_at else None,
                "published_at": t.published_at.isoformat() if t.published_at else None,
            }
            for t in rows
        ]
    }


@router.get("/timetables/{tt_id}", dependencies=[require(READ)])
async def get_timetable(
    tt_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    section_id: uuid.UUID | None = None,
    teacher_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    tt = await _tt(db, actor, tt_id, READ)
    return await service.grid(db, tt, section_id, teacher_id)


@router.put("/timetables/{tt_id}/slots", dependencies=[require(MANAGE)])
async def put_slot(
    tt_id: uuid.UUID, body: SlotIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    tt = await service.editable(db, await _tt(db, actor, tt_id, MANAGE), actor.account_id)
    section = await db.get(Section, body.section_id)
    if section is None or section.school_id != tt.school_id:
        raise NotFound(code="record.not_found")
    s = await tt_settings(request, db, actor, tt.school_id)
    row = await service.put_slot(
        db,
        tt,
        section,
        body.day,
        body.period,
        body.subject_id,
        body.teacher_id,
        body.room_id,
        body.locked,
        s,
        actor.account_id,
    )
    return {
        "id": str(row.id),
        "day": row.day,
        "period": row.period,
        "locked": row.locked,
        "timetable_id": str(tt.id),
        "timetable_status": tt.status,
    }


@router.delete("/timetables/{tt_id}/slots", dependencies=[require(MANAGE)])
async def delete_slot(
    tt_id: uuid.UUID, body: SlotOut, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Removes a period. On the published timetable the removal goes into its draft copy."""
    not_during_support(actor)
    tt = await service.editable(db, await _tt(db, actor, tt_id, MANAGE), actor.account_id)
    n = await service.delete_slot(
        db,
        tt,
        {
            "section_id": body.section_id,
            "day": body.day,
            "period": body.period,
            "subject_id": body.subject_id,
        },
        actor.account_id,
    )
    return {"deleted": n, "timetable_id": str(tt.id), "timetable_status": tt.status}


@router.post("/timetables/{tt_id}/generate", dependencies=[require(MANAGE)])
async def run_generate(
    tt_id: uuid.UUID,
    request: Request,
    response: Response,
    actor: CurrentActor,
    db: TenantDB,
    background: bool = False,
) -> dict[str, Any]:
    """Fills the draft from class subjects and teachers. Locked slots stay. With
    background=true the solver is queued (202) and followed at GET /jobs/{id}."""
    from app.core.http.errors import Conflict

    not_during_support(actor)
    tt = await _tt(db, actor, tt_id, MANAGE)
    if tt.status != "draft":
        raise Conflict("Only a draft can be generated", code="timetable.not_draft")
    s = await tt_settings(request, db, actor, tt.school_id)
    if background:
        job = await jobs.enqueue(
            db,
            tt_jobs.GENERATE,
            {"timetable_id": str(tt.id), "settings": s.model_dump(mode="json")},
            org_id=actor.org_id,
            account_id=actor.account_id,
            school_id=tt.school_id,
        )
        response.status_code = 202
        return jobs.accepted(job)
    return await tt_jobs.generate_and_audit(db, tt, s, actor.account_id)


@router.get("/timetables/{tt_id}/clashes", dependencies=[require(READ)])
async def list_clashes(tt_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """What would stop this timetable being published, so it can be fixed first."""
    tt = await _tt(db, actor, tt_id, READ)
    found = await service.timetable_clashes(db, tt)
    return {"timetable_id": str(tt.id), "clashes": found}


@router.post("/timetables/{tt_id}/publish", dependencies=[require(PUBLISH)])
async def publish(
    tt_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    background: bool = False,
) -> dict[str, Any]:
    """With background=true the clash check and publishing run in a job (202)."""
    not_during_support(actor)
    tt = await _tt(db, actor, tt_id, PUBLISH)
    if background:
        from app.modules.access import job_actor

        params = {"timetable_id": str(tt.id)}
        return await job_actor.start(db, actor, response, tt_jobs.PUBLISH, params, tt.school_id)
    tt = await service.publish(db, tt, actor.account_id)
    return {"id": str(tt.id), "status": tt.status}


# Substitutions --------------------------------------------------------------------------


class SubIn(BaseModel):
    date: date
    slot_id: uuid.UUID
    substitute_id: uuid.UUID
    reason: str | None = Field(default=None, max_length=200)


@router.get("/substitutions/suggest", dependencies=[require(SUB)])
async def suggest(
    year_id: uuid.UUID, on: date, teacher_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    year = await _year(db, actor, year_id, SUB)
    return {"date": on.isoformat(), "periods": await service.suggest(db, year, on, teacher_id)}


@router.post("/substitutions", status_code=201, dependencies=[require(SUB)])
async def add_sub(body: SubIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    slot = await db.get(TimetableSlot, body.slot_id)
    if slot is None:
        raise NotFound(code="record.not_found")
    tt = await _tt(db, actor, slot.timetable_id, SUB)
    year = await db.get(AcademicYear, tt.year_id)
    assert year is not None
    row = await service.substitute(
        db, year, body.date, slot, body.substitute_id, body.reason, actor.account_id
    )
    await audit(
        db,
        "timetable.substitution.added",
        target_type="substitution",
        target_id=row.id,
        school_id=row.school_id,
        changes={
            "date": row.on_date.isoformat(),
            "period": row.period,
            "slot_id": str(slot.id),
            "section_id": str(row.section_id),
            "absent_teacher_id": str(row.absent_teacher_id) if row.absent_teacher_id else None,
            "substitute_id": str(row.substitute_id),
            "reason": row.reason,
        },
    )
    return {
        "id": str(row.id),
        "date": row.on_date.isoformat(),
        "period": row.period,
        "section_id": str(row.section_id),
        "substitute_id": str(row.substitute_id),
    }


class SubCancelIn(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


@router.post("/substitutions/{sub_id}/cancel", dependencies=[require(SUB)])
async def cancel_sub(
    sub_id: uuid.UUID, body: SubCancelIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Cancels cover; the covering teacher is told and the cancellation is audited."""
    not_during_support(actor)
    sub = await db.get(Substitution, sub_id)
    if sub is None:
        raise NotFound(code="record.not_found")
    _school(actor, SUB, sub.school_id)
    await service.cancel_one(db, sub, body.reason, actor.account_id)
    return {"id": str(sub_id), "cancelled": True}


@router.get("/substitutions", dependencies=[require(READ)])
async def list_subs(
    school_id: uuid.UUID, on: date, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    _school(actor, READ, school_id)
    rows = await db.execute(
        select(Substitution)
        .where(Substitution.school_id == school_id, Substitution.on_date == on)
        .order_by(Substitution.period)
    )
    return {
        "items": [
            {
                "id": str(s.id),
                "period": s.period,
                "section_id": str(s.section_id),
                "absent_teacher_id": str(s.absent_teacher_id) if s.absent_teacher_id else None,
                "substitute_id": str(s.substitute_id),
                "reason": s.reason,
            }
            for s in rows.scalars()
        ]
    }
