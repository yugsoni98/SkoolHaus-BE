"""/api/v1/attendance: registers, leave, summaries, reports, staff days and devices."""

import uuid
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app.core.db.ids import uuid7
from app.core.http.deps import TenantDB
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.core.text import Clean
from app.modules.academic.models import AcademicYear, Section
from app.modules.access import job_actor
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.attendance import jobs as att_jobs
from app.modules.attendance import leave, sheet, staffdays, summary, sync
from app.modules.attendance.models import AttendanceDevice, DeviceUser, LeaveRequest
from app.modules.attendance.settings import AttendanceSettings
from app.modules.audit.writer import audit, audit_download
from app.modules.people.models import Enrolment, StaffProfile, Student
from app.modules.people.students import current_enrolment
from app.modules.platform import settings_store

router = APIRouter()

READ, MARK, LATE = "attendance.read", "attendance.mark", "attendance.edit_late"
LEAVE, REPORT = "attendance.leave.approve", "attendance.report.read"
STAFF_R, STAFF_W, DEVICE = (
    "attendance.staff.read",
    "attendance.staff.manage",
    "attendance.device.manage",
)


async def att_settings(
    request: Request, db: TenantDB, actor: Actor, school_id: uuid.UUID
) -> AttendanceSettings:
    s: AttendanceSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, school_id, "attendance"
    )
    return s


async def _section(
    db: TenantDB, actor: Actor, section_id: uuid.UUID, code: str
) -> tuple[Section, AcademicYear]:
    section = await db.get(Section, section_id)
    if section is None or not actor.scope_for(code).covers_section(section.school_id, section.id):
        raise NotFound(code="record.not_found")
    year = await db.get(AcademicYear, section.year_id)
    assert year is not None
    return section, year


def can_edit_late(actor: Actor, section: Section) -> bool:
    return actor.has(LATE) and actor.scope_for(LATE).covers_section(section.school_id, section.id)


def _school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    if not actor.scope_for(code).covers_school(school_id):
        raise NotFound(code="record.not_found")


# The register ---------------------------------------------------------------------------


class MarkIn(BaseModel):
    student_id: uuid.UUID
    mark: str = Field(pattern="^(P|A|L|H|LV|OD)$")
    note: str | None = Field(default=None, max_length=200)


class SheetIn(BaseModel):
    date: date
    period: int = Field(0, ge=0, le=16)
    version: int = Field(0, ge=0)
    subject_id: uuid.UUID | None = None
    marks: list[MarkIn] = Field(default_factory=list, max_length=200)


@router.get("/sections/{section_id}/sheet", dependencies=[require(READ)])
async def get_sheet(
    section_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    on: date | None = None,
    period: int = 0,
) -> dict[str, Any]:
    section, year = await _section(db, actor, section_id, READ)
    s = await att_settings(request, db, actor, section.school_id)
    return await sheet.read(
        db, section, year, on or sheet.today(), period, s, can_edit_late(actor, section)
    )


class VoidIn(BaseModel):
    date: date
    period: int = Field(0, ge=0, le=16)
    reason: str = Field(min_length=3, max_length=300)


@router.post("/sections/{section_id}/sheet/void", dependencies=[require(LATE)])
async def void_sheet(
    section_id: uuid.UUID, body: VoidIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Voids a register taken by mistake: it stays on record but counts nowhere."""
    not_during_support(actor)
    section, year = await _section(db, actor, section_id, LATE)
    await sheet.void(db, section, body.date, body.period, body.reason, actor.account_id)
    s = await att_settings(request, db, actor, section.school_id)
    return await sheet.read(db, section, year, body.date, body.period, s, True)


@router.put("/sections/{section_id}/sheet", dependencies=[require(MARK)])
async def put_sheet(
    section_id: uuid.UUID, body: SheetIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """The whole class in one call. Pupils left out count as present."""
    not_during_support(actor)
    section, year = await _section(db, actor, section_id, MARK)
    s = await att_settings(request, db, actor, section.school_id)
    return await sheet.save(
        db,
        section,
        year,
        body.date,
        body.period,
        [sheet.MarkIn(m.student_id, m.mark, m.note) for m in body.marks],
        body.version,
        body.subject_id,
        s,
        actor.account_id,
        can_edit_late(actor, section),
    )


# Leave ----------------------------------------------------------------------------------


class LeaveIn(BaseModel):
    student_id: uuid.UUID
    from_date: date
    to_date: date
    kind: str = Field(pattern="^(medical|family|bereavement|sports|other)$")
    reason: str = Field(min_length=3, max_length=500)
    document_id: uuid.UUID | None = None


class LeaveDecideIn(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=300)


async def _pupil_section(db: TenantDB, actor: Actor, student_id: uuid.UUID, code: str) -> Student:
    student = await db.get(Student, student_id)
    enrolment = await current_enrolment(db, student_id) if student else None
    if (
        student is None
        or enrolment is None
        or not actor.scope_for(code).covers_section(student.school_id, enrolment.section_id)
    ):
        raise NotFound(code="record.not_found")
    return student


@router.post("/leave", status_code=201, dependencies=[require(LEAVE)])
async def office_leave(body: LeaveIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """A leave letter the office or class teacher received."""
    not_during_support(actor)
    student = await _pupil_section(db, actor, body.student_id, LEAVE)
    row = await leave.ask(
        db,
        student,
        body.from_date,
        body.to_date,
        body.kind,
        body.reason,
        body.document_id,
        actor.account_id,
        sheet.today(),
    )
    return leave.leave_out(row)


@router.get("/leave", dependencies=[require(READ)])
async def list_leave(
    actor: CurrentActor,
    db: TenantDB,
    section_id: uuid.UUID | None = None,
    status: str | None = "pending",
) -> dict[str, object]:
    from sqlalchemy import select

    stmt = select(LeaveRequest).where(LeaveRequest.student_id.is_not(None))
    if section_id is not None:
        await _section(db, actor, section_id, READ)
        stmt = stmt.where(
            LeaveRequest.student_id.in_(
                select(Enrolment.student_id).where(Enrolment.section_id == section_id)
            )
        )
    if status:
        stmt = stmt.where(LeaveRequest.status == status)
    rows = (await db.execute(stmt.order_by(LeaveRequest.from_date).limit(500))).scalars().all()
    out = []
    for r in rows:
        try:
            assert r.student_id is not None
            await _pupil_section(db, actor, r.student_id, READ)
        except NotFound:
            continue
        out.append(leave.leave_out(r))
    return {"items": out}


@router.post("/leave/{leave_id}/decide", dependencies=[require(LEAVE)])
async def decide_leave(
    leave_id: uuid.UUID, body: LeaveDecideIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await db.get(LeaveRequest, leave_id)
    if row is None or row.student_id is None:
        raise NotFound(code="record.not_found")
    await _pupil_section(db, actor, row.student_id, LEAVE)
    return leave.leave_out(await leave.decide(db, row, body.approve, body.note, actor.account_id))


# Summaries and reports ----------------------------------------------------------------


@router.get("/students/{student_id}/summary", dependencies=[require(READ)])
async def student_summary(
    student_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    as_of: date | None = None,
) -> dict[str, Any]:
    student = await _pupil_section(db, actor, student_id, READ)
    enrolment = await current_enrolment(db, student.id)
    assert enrolment is not None
    year = await db.get(AcademicYear, enrolment.year_id)
    assert year is not None
    s = await att_settings(request, db, actor, student.school_id)
    day = as_of or sheet.today()
    t = (await summary.tallies(db, year, day, s, [student.id])).get(student.id, summary.Tally())
    return {
        "student_id": str(student.id),
        "year_id": str(year.id),
        "as_of": day.isoformat(),
        **t.out(s),
    }


@router.get("/reports/shortage", dependencies=[require(REPORT)])
async def shortage(
    year_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    as_of: date | None = None,
) -> Response:
    """Pupils under the board's minimum, as of a day (CBSE counts to 1 January)."""
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    scope = actor.scope_for(REPORT)
    only: list[uuid.UUID] | None = None
    if not scope.covers_school(year.school_id):
        if year.school_id not in scope.section_schools:
            raise NotFound(code="record.not_found")
        from sqlalchemy import select

        only = list(
            (
                await db.execute(
                    select(Enrolment.student_id).where(
                        Enrolment.year_id == year.id, Enrolment.section_id.in_(scope.sections)
                    )
                )
            ).scalars()
        )
    s = await att_settings(request, db, actor, year.school_id)
    day = as_of or sheet.today()
    body, count = await summary.shortage_csv(db, year, day, s, only)
    await audit_download(
        db,
        "attendance.shortage",
        fmt="csv",
        target_type="academic_year",
        target_id=year.id,
        rows=count,
        school_id=year.school_id,
        as_of=day,
    )
    return Response(
        body.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="attendance-shortage-{day}.csv"'},
    )


@router.get("/reports/daily", dependencies=[require(REPORT)])
async def daily(
    year_id: uuid.UUID,
    start: date,
    end: date,
    actor: CurrentActor,
    db: TenantDB,
) -> dict[str, Any]:
    """Marks per day across the sections this person can see, for dashboards. One register
    counts per section and day: the daily one (period 0), or in a period-wise school the
    first period taken that day."""
    from sqlalchemy import func, select

    from app.modules.attendance.models import AttendanceMark, AttendanceSession

    if end < start or (end - start).days > 92:
        raise ValidationFailed("Ask for at most 92 days at a time", code="attendance.range")
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    scope = actor.scope_for(REPORT)
    sections = select(Section.id).where(Section.year_id == year.id)
    if not scope.covers_school(year.school_id):
        if year.school_id not in scope.section_schools:
            raise NotFound(code="record.not_found")
        sections = sections.where(Section.id.in_(scope.sections))
    section_ids = list((await db.execute(sections)).scalars())
    taken_here = (
        AttendanceSession.year_id == year.id,
        AttendanceSession.section_id.in_(section_ids),
        AttendanceSession.on_date >= start,
        AttendanceSession.on_date <= end,
        AttendanceSession.voided_at.is_(None),
    )
    first = (
        select(
            AttendanceSession.section_id.label("sec"),
            AttendanceSession.on_date.label("on"),
            func.min(AttendanceSession.period).label("period"),
        )
        .where(*taken_here)
        .group_by(AttendanceSession.section_id, AttendanceSession.on_date)
        .subquery()
    )
    live = (
        *taken_here,
        AttendanceSession.section_id == first.c.sec,
        AttendanceSession.on_date == first.c.on,
        AttendanceSession.period == first.c.period,
    )
    found = (
        await db.execute(
            select(
                AttendanceSession.on_date,
                AttendanceSession.section_id,
                AttendanceMark.mark,
                func.count(),
            )
            .join(AttendanceMark, AttendanceMark.session_id == AttendanceSession.id)
            .where(*live)
            .group_by(AttendanceSession.on_date, AttendanceSession.section_id, AttendanceMark.mark)
        )
    ).all()
    # a day the calendar now says is closed leaves the figures, like a voided register
    closed = await summary.off_days(db, year, {(sec, on) for on, sec, _, _ in found})
    rows = [(on, mark, n) for on, sec, mark, n in found if on not in closed.get(sec, set())]
    taken: dict[date, int] = {}
    for on, sec in {(on, sec) for on, sec, _, _ in found}:
        if on not in closed.get(sec, set()):
            taken[on] = taken.get(on, 0) + 1
    names = {
        "P": "present",
        "L": "late",
        "H": "half_day",
        "A": "absent",
        "LV": "leave",
        "OD": "on_duty",
    }
    days: dict[date, dict[str, Any]] = {}
    for on, mark, n in rows:
        d = days.setdefault(on, {"date": on.isoformat(), **{v: 0 for v in names.values()}})
        d[names.get(mark, "absent")] += n
    items = []
    for on in sorted(days):
        d = days[on]
        marked = sum(d[v] for v in names.values())
        attended = d["present"] + d["late"] + d["on_duty"] + d["half_day"] / 2
        d["marked"] = marked
        d["percent"] = round(attended * 100 / marked, 1) if marked else None
        d["sections_taken"] = taken.get(on, 0)
        items.append(d)
    return {"sections": len(section_ids), "items": items}


@router.post("/years/{year_id}/udise-days", dependencies=[require(REPORT)])
async def udise_days(
    year_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    as_of: date | None = None,
    background: bool = False,
) -> dict[str, Any]:
    """Fills days attended on each enrolment for the UDISE+ export. With background=true a
    job fills them (202) and answers the same."""
    not_during_support(actor)
    year = await db.get(AcademicYear, year_id)
    if year is None:
        raise NotFound(code="record.not_found")
    _school(actor, REPORT, year.school_id)
    s = await att_settings(request, db, actor, year.school_id)
    day = as_of or sheet.today()
    if background:
        params = {
            "year_id": str(year.id),
            "as_of": day.isoformat(),
            "settings": s.model_dump(mode="json"),
        }
        return await job_actor.start(
            db, actor, response, att_jobs.UDISE_DAYS, params, year.school_id
        )
    return await att_jobs.fill_udise_days(db, year, s, day)


# Offline marking ------------------------------------------------------------------------


class SyncSheet(BaseModel):
    client_id: str = Field(min_length=1, max_length=64)
    section_id: uuid.UUID
    date: date
    period: int = Field(0, ge=0, le=16)
    version: int = Field(0, ge=0)
    marks: list[MarkIn] = Field(default_factory=list, max_length=200)


class SyncIn(BaseModel):
    sheets: list[SyncSheet] = Field(max_length=50)


@router.get("/sync", dependencies=[require(MARK)])
async def sync_pull(
    actor: CurrentActor,
    db: TenantDB,
    since: datetime | None = None,
    school_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """The sections this account marks, their pupils and registers changed since a cursor."""
    from sqlalchemy import select

    scope = actor.scope_for(MARK)
    stmt = (
        select(Section)
        .join(AcademicYear, AcademicYear.id == Section.year_id)
        .where(AcademicYear.status == "active")
    )
    if school_id is not None and scope.covers_school(school_id):
        stmt = stmt.where(Section.school_id == school_id)
    else:
        stmt = stmt.where(Section.id.in_(scope.sections))
    sections = list((await db.execute(stmt.order_by(Section.id))).scalars())
    return await sync.pull(db, sections, since)


@router.post("/sync", dependencies=[require(MARK)])
async def sync_push(
    body: SyncIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    not_during_support(actor)

    async def load(section_id: uuid.UUID) -> tuple[Section, AcademicYear]:
        return await _section(db, actor, section_id, MARK)

    async def settings_for(school_id: uuid.UUID) -> AttendanceSettings:
        return await att_settings(request, db, actor, school_id)

    items = [
        {
            "client_id": x.client_id,
            "section_id": x.section_id,
            "date": x.date,
            "period": x.period,
            "version": x.version,
            "marks": [sheet.MarkIn(m.student_id, m.mark, m.note) for m in x.marks],
        }
        for x in body.sheets
    ]
    results = await sync.push(
        db, items, load, settings_for, actor.account_id, lambda sec: can_edit_late(actor, sec)
    )
    return {"results": results}


# Staff ----------------------------------------------------------------------------------


class StaffDayIn(BaseModel):
    staff_id: uuid.UUID
    date: date
    status: str = Field(pattern="^(present|absent|half_day|leave|on_duty)$")
    note: str | None = Field(default=None, max_length=200)


class StaffLeaveIn(BaseModel):
    staff_id: uuid.UUID
    from_date: date
    to_date: date
    kind: str = Field(pattern="^(casual|sick|earned|maternity|duty|other)$")
    reason: str = Field(min_length=3, max_length=500)


async def _staff(db: TenantDB, actor: Actor, staff_id: uuid.UUID, code: str) -> StaffProfile:
    row = await db.get(StaffProfile, staff_id)
    if row is None or not actor.scope_for(code).covers_school(row.main_school_id):
        raise NotFound(code="record.not_found")
    return row


@router.get("/staff/day", dependencies=[require(STAFF_R)])
async def staff_day(
    school_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    on: date | None = None,
) -> dict[str, object]:
    """Each person's day, with what needs a look: missing out, late, leave clashes and
    punches a machine's wrong clock made, which are kept but not counted."""
    _school(actor, STAFF_R, school_id)
    day = on or sheet.today()
    s = await att_settings(request, db, actor, school_id)
    return {
        "date": day.isoformat(),
        "rules": {
            "day_starts": s.staff_day_starts,
            "late_grace_minutes": s.staff_late_grace_minutes,
            "double_tap_minutes": s.punch_double_tap_minutes,
            "future_minutes": s.punch_future_minutes,
            "half_day_hours": s.staff_half_day_hours,
        },
        "items": await staffdays.day_list(db, school_id, day, s),
    }


@router.put("/staff/day", dependencies=[require(STAFF_W)])
async def set_staff_day(body: StaffDayIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    staff = await _staff(db, actor, body.staff_id, STAFF_W)
    if body.date > sheet.today():
        raise ValidationFailed("Not for a future day", code="attendance.future")
    row = await staffdays.set_day(db, staff, body.date, body.status, body.note, actor.account_id)
    return {"staff_id": str(staff.id), "date": row.on_date.isoformat(), "status": row.status}


@router.post("/staff/leave", status_code=201, dependencies=[require(STAFF_W)])
async def staff_leave(body: StaffLeaveIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    staff = await _staff(db, actor, body.staff_id, STAFF_W)
    row = await staffdays.ask_leave(
        db, staff, body.from_date, body.to_date, body.kind, body.reason, actor.account_id
    )
    return leave.leave_out(row)


@router.get("/staff/leave", dependencies=[require(STAFF_R)])
async def list_staff_leave(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB, status: str | None = "pending"
) -> dict[str, object]:
    from sqlalchemy import select

    _school(actor, STAFF_R, school_id)
    stmt = select(LeaveRequest).where(
        LeaveRequest.staff_id.is_not(None), LeaveRequest.school_id == school_id
    )
    if status:
        stmt = stmt.where(LeaveRequest.status == status)
    rows = await db.execute(stmt.order_by(LeaveRequest.from_date).limit(500))
    return {"items": [leave.leave_out(r) for r in rows.scalars()]}


@router.post("/staff/leave/{leave_id}/decide", dependencies=[require(STAFF_W)])
async def decide_staff_leave(
    leave_id: uuid.UUID, body: LeaveDecideIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    not_during_support(actor)
    row = await db.get(LeaveRequest, leave_id)
    if row is None or row.staff_id is None:
        raise NotFound(code="record.not_found")
    await _staff(db, actor, row.staff_id, STAFF_W)
    done, info = await staffdays.decide_leave(db, row, body.approve, body.note, actor.account_id)
    return leave.leave_out(done) | info


# Punch machines -------------------------------------------------------------------------


class DeviceIn(BaseModel):
    school_id: uuid.UUID
    serial: str = Field(min_length=4, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    name: Annotated[str, Clean, Field(min_length=1, max_length=80)]
    allowed_ip: str | None = Field(default=None, max_length=45)


class DeviceUserIn(BaseModel):
    school_id: uuid.UUID
    pin: str = Field(min_length=1, max_length=20, pattern=r"^[0-9A-Za-z]+$")
    staff_id: uuid.UUID | None = None
    student_id: uuid.UUID | None = None


@router.post("/devices", status_code=201, dependencies=[require(DEVICE)])
async def add_device(body: DeviceIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    import ipaddress

    from sqlalchemy import text

    not_during_support(actor)
    _school(actor, DEVICE, body.school_id)
    if body.allowed_ip:
        try:
            ipaddress.ip_address(body.allowed_ip)
        except ValueError:
            raise ValidationFailed("Not an IP address", code="attendance.ip") from None
    taken = (
        await db.execute(text("SELECT 1 FROM device_route WHERE serial = :s"), {"s": body.serial})
    ).first()
    if taken:
        raise Conflict("This machine is already registered", code="attendance.device_taken")
    from app.modules.attendance.device_router import new_key

    key, key_hash = new_key()
    dev = AttendanceDevice(
        id=uuid7(),
        org_id=actor.org_id,
        school_id=body.school_id,
        serial=body.serial,
        name=body.name,
        allowed_ip=body.allowed_ip,
        key_hash=key_hash,
        created_by=actor.account_id,
    )
    db.add(dev)
    await db.execute(
        text("INSERT INTO device_route (serial, org_id) VALUES (:s, :o)"),
        {"s": body.serial, "o": actor.org_id},
    )
    await db.flush()
    await audit(
        db,
        "attendance.device.added",
        target_type="attendance_device",
        target_id=dev.id,
        school_id=dev.school_id,
        changes={"serial": dev.serial, "name": dev.name, "allowed_ip": dev.allowed_ip},
    )
    return _device_out(dev) | _key_out(key)


def _key_out(key: str) -> dict[str, Any]:
    """The key is shown this once; only its hash is kept."""
    return {"key": key, "push_path": f"/iclock/k/{key}/"}


def _device_out(d: AttendanceDevice) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "school_id": str(d.school_id),
        "serial": d.serial,
        "name": d.name,
        "allowed_ip": d.allowed_ip,
        "has_key": bool(d.key_hash),
        # a machine with neither a key nor a pinned address is never heard
        "can_be_heard": bool(d.key_hash or d.allowed_ip),
        "active": d.active,
        "last_seen": d.last_seen.isoformat() if d.last_seen else None,
        "refused_at": d.refused_at.isoformat() if d.refused_at else None,
        "refused_ip": d.refused_ip,
        "refused_count": d.refused_count or 0,
    }


@router.post("/devices/{device_id}/key", dependencies=[require(DEVICE)])
async def new_device_key(device_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """Make a new key for a machine. The old key stops working at once, so the machine's
    server path has to be changed to the new one."""
    from app.modules.attendance.device_router import new_key

    not_during_support(actor)
    dev = await db.get(AttendanceDevice, device_id)
    if dev is None:
        raise NotFound(code="record.not_found")
    _school(actor, DEVICE, dev.school_id)
    key, dev.key_hash = new_key()
    dev.refused_count = 0
    dev.updated_by = actor.account_id
    await db.flush()
    await audit(
        db,
        "attendance.device.key_changed",
        target_type="attendance_device",
        target_id=dev.id,
        school_id=dev.school_id,
        changes={"serial": dev.serial},
    )
    return _device_out(dev) | _key_out(key)


@router.get("/devices", dependencies=[require(DEVICE)])
async def list_devices(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    from sqlalchemy import func, select

    from app.modules.attendance.models import DevicePunch

    _school(actor, DEVICE, school_id)
    rows = await db.execute(select(AttendanceDevice).where(AttendanceDevice.school_id == school_id))
    # punches a wrong clock made: kept, but counted nowhere until the clock is fixed
    flagged = dict(
        (
            await db.execute(
                select(DevicePunch.device_id, func.count())
                .where(DevicePunch.school_id == school_id, DevicePunch.flag.is_not(None))
                .group_by(DevicePunch.device_id)
            )
        ).all()
    )
    return {
        "items": [
            _device_out(d) | {"clock_flagged": int(flagged.get(d.id, 0))} for d in rows.scalars()
        ]
    }


@router.put("/device-users", dependencies=[require(DEVICE)])
async def set_device_user(
    body: DeviceUserIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Which person a user id on the machines stands for."""
    from sqlalchemy.dialects.postgresql import insert

    not_during_support(actor)
    _school(actor, DEVICE, body.school_id)
    if (body.staff_id is None) == (body.student_id is None):
        raise ValidationFailed("Give a staff member or a pupil", code="attendance.device_user")
    if body.staff_id and (await _staff(db, actor, body.staff_id, DEVICE)) is None:
        raise NotFound(code="record.not_found")
    if body.student_id:
        st = await db.get(Student, body.student_id)
        if st is None or st.school_id != body.school_id:
            raise NotFound(code="record.not_found")
    from sqlalchemy import select

    old = (
        await db.execute(
            select(DeviceUser).where(
                DeviceUser.school_id == body.school_id, DeviceUser.pin == body.pin
            )
        )
    ).scalar_one_or_none()
    was = (
        {
            "staff_id": str(old.staff_id) if old.staff_id else None,
            "student_id": str(old.student_id) if old.student_id else None,
        }
        if old
        else None
    )
    ins = insert(DeviceUser).values(
        id=uuid7(),
        org_id=actor.org_id,
        school_id=body.school_id,
        pin=body.pin,
        staff_id=body.staff_id,
        student_id=body.student_id,
        created_by=actor.account_id,
    )
    await db.execute(
        ins.on_conflict_do_update(
            index_elements=["school_id", "pin"],
            set_={"staff_id": ins.excluded.staff_id, "student_id": ins.excluded.student_id},
        )
    )
    now = {
        "staff_id": str(body.staff_id) if body.staff_id else None,
        "student_id": str(body.student_id) if body.student_id else None,
    }
    redone = await _rematch_punches(request, db, actor, body, old.staff_id if old else None)
    await audit(
        db,
        "attendance.device_user.matched",
        target_type="device_user",
        target_id=old.id if old else None,
        school_id=body.school_id,
        changes={"machine_user_id": body.pin, "from": was, "to": now, "days_redone": redone},
    )
    return {
        "pin": body.pin,
        "staff_id": str(body.staff_id) if body.staff_id else None,
        "student_id": str(body.student_id) if body.student_id else None,
        "days_redone": redone,
    }


async def _rematch_punches(
    request: Request,
    db: TenantDB,
    actor: Actor,
    body: DeviceUserIn,
    old_staff_id: uuid.UUID | None,
) -> int:
    """Punches the machines sent under this user id, before it was matched or while it
    stood for someone else, now belong to the person it stands for; the staff days of
    both are worked out again."""
    from sqlalchemy import select, update

    from app.core.clock import school_date
    from app.modules.attendance.models import DevicePunch

    found = (
        await db.execute(
            select(DevicePunch.punched_at, DevicePunch.flag).where(
                DevicePunch.school_id == body.school_id, DevicePunch.pin == body.pin
            )
        )
    ).all()
    if not found:
        return 0
    await db.execute(
        update(DevicePunch)
        .where(DevicePunch.school_id == body.school_id, DevicePunch.pin == body.pin)
        .values(staff_id=body.staff_id, student_id=body.student_id)
    )
    dates = sorted({school_date(at) for at, flag in found if flag is None})
    s = await att_settings(request, db, actor, body.school_id)
    redone = 0
    for sid in {old_staff_id, body.staff_id} - {None}:
        staff = await db.get(StaffProfile, sid)
        if staff is None:
            continue
        for on in dates:
            await staffdays.rebuild_day(db, staff, on, s)
        redone += len(dates)
    return redone


class DevicePatch(BaseModel):
    name: Annotated[str | None, Clean] = Field(default=None, min_length=1, max_length=80)
    allowed_ip: str | None = Field(default=None, max_length=45)
    active: bool | None = None


@router.patch("/devices/{device_id}", dependencies=[require(DEVICE)])
async def edit_device(
    device_id: uuid.UUID, body: DevicePatch, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Rename a machine, change the network it may send from, or switch it off."""
    import ipaddress

    not_during_support(actor)
    dev = await db.get(AttendanceDevice, device_id)
    if dev is None:
        raise NotFound(code="record.not_found")
    _school(actor, DEVICE, dev.school_id)
    data = body.model_dump(exclude_unset=True)
    was = {k: getattr(dev, k) for k in data}
    if data.get("allowed_ip"):
        try:
            ipaddress.ip_address(data["allowed_ip"])
        except ValueError:
            raise ValidationFailed("Not an IP address", code="attendance.ip") from None
    for k, v in data.items():
        if k == "active" and v is None:
            continue
        setattr(dev, k, v or None if k == "allowed_ip" else v)
    dev.updated_by = actor.account_id
    await db.flush()

    await audit(
        db,
        "attendance.device.changed",
        target_type="attendance_device",
        target_id=dev.id,
        school_id=dev.school_id,
        changes={k: {"from": was.get(k), "to": getattr(dev, k)} for k in data},
    )
    return _device_out(dev)


@router.get("/device-users", dependencies=[require(DEVICE)])
async def list_device_users(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    """Every user id on the machines and who it stands for, plus ids seen in punches that
    no one has been matched to yet."""
    from sqlalchemy import func, select

    from app.modules.attendance.models import DevicePunch
    from app.modules.identity.models import Person, UserAccount
    from app.modules.people.students import full_name

    _school(actor, DEVICE, school_id)
    rows = list(
        (
            await db.execute(
                select(DeviceUser).where(DeviceUser.school_id == school_id).order_by(DeviceUser.pin)
            )
        ).scalars()
    )
    names: dict[uuid.UUID, str] = {}
    staff_ids = [r.staff_id for r in rows if r.staff_id]
    pupil_ids = [r.student_id for r in rows if r.student_id]
    if staff_ids:
        for sid, p in (
            await db.execute(
                select(StaffProfile.id, Person)
                .join(UserAccount, UserAccount.id == StaffProfile.account_id)
                .join(Person, Person.id == UserAccount.person_id)
                .where(StaffProfile.id.in_(staff_ids))
            )
        ).all():
            names[sid] = full_name(p)
    if pupil_ids:
        for sid, p in (
            await db.execute(
                select(Student.id, Person)
                .join(Person, Person.id == Student.person_id)
                .where(Student.id.in_(pupil_ids))
            )
        ).all():
            names[sid] = full_name(p)
    known = {r.pin for r in rows}
    unmatched = [
        {"pin": pin, "punches": int(n), "last": last.isoformat()}
        for pin, n, last in (
            await db.execute(
                select(DevicePunch.pin, func.count(), func.max(DevicePunch.punched_at))
                .where(DevicePunch.school_id == school_id)
                .group_by(DevicePunch.pin)
                .order_by(DevicePunch.pin)
            )
        ).all()
        if pin not in known
    ]
    return {
        "items": [
            {
                "id": str(r.id),
                "pin": r.pin,
                "staff_id": str(r.staff_id) if r.staff_id else None,
                "student_id": str(r.student_id) if r.student_id else None,
                "name": names.get(r.staff_id or r.student_id),  # type: ignore[arg-type]
            }
            for r in rows
        ],
        "unmatched": unmatched[:500],
    }


@router.delete("/device-users/{user_id}", status_code=204, dependencies=[require(DEVICE)])
async def delete_device_user(user_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> Response:
    not_during_support(actor)
    row = await db.get(DeviceUser, user_id)
    if row is None:
        raise NotFound(code="record.not_found")
    _school(actor, DEVICE, row.school_id)
    await db.delete(row)
    await audit(
        db,
        "attendance.device_user.removed",
        target_type="device_user",
        target_id=row.id,
        school_id=row.school_id,
        changes={
            "machine_user_id": row.pin,
            "staff_id": str(row.staff_id) if row.staff_id else None,
            "student_id": str(row.student_id) if row.student_id else None,
        },
    )
    return Response(status_code=204)


# Setup and the month register ------------------------------------------------------------


@router.get("/setup", dependencies=[require(READ)])
async def setup(
    school_id: uuid.UUID, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """How the school takes attendance, for the register screen."""
    if not actor.scope_for(READ).touches_school(school_id):
        raise NotFound(code="record.not_found")
    s = await att_settings(request, db, actor, school_id)
    return {
        "mode": s.mode,
        "periods_per_day": s.periods_per_day,
        "minimum_percent": s.minimum_percent,
        "edit_window_hours": s.edit_window_hours,
    }


@router.get("/sections/{section_id}/register", dependencies=[require(READ)])
async def month_register(
    section_id: uuid.UUID,
    month: str,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    format: str = "xlsx",
    background: bool = False,
) -> Any:
    """The month's register as a sheet: a row per pupil, a column per day. In period mode a
    day shows the periods present, such as 6/8. With background=true a job makes it (202)."""
    import re

    if not re.fullmatch(r"\d{4}-\d{2}", month) or format not in ("xlsx", "csv"):
        raise ValidationFailed("Give the month as 2026-08", code="attendance.month")
    section, _year = await _section(db, actor, section_id, READ)
    y, m = int(month[:4]), int(month[5:])
    if not 1 <= m <= 12:
        raise ValidationFailed("Give the month as 2026-08", code="attendance.month")
    s = await att_settings(request, db, actor, section.school_id)
    if background:
        params = {
            "section_id": str(section.id),
            "month": month,
            "format": format,
            "settings": s.model_dump(mode="json"),
        }
        return await job_actor.start(
            db, actor, response, att_jobs.REGISTER, params, section.school_id
        )
    data, name, media, _n = await att_jobs.register_file(db, section, y, m, format, s)
    return Response(
        data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )
