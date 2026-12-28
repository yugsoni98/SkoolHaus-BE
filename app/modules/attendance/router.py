"""/api/v1/attendance: registers, leave, summaries, reports, staff days and devices."""

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.modules.academic.models import AcademicYear, Section
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.attendance import sheet
from app.modules.attendance.settings import AttendanceSettings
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
