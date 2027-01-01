"""Fee heads and structures. A structure is drafted, then approved with the fee committee's
reference and locked: invoices never charge more than an approved structure says."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import AcademicYear
from app.modules.audit.writer import audit, diff
from app.modules.fees.models import (
    FeeHead,
    FeeInstalment,
    FeeStructure,
    FeeStructureLine,
    LateFeeRule,
)
from app.modules.fees.schemas import HeadIn, StructureIn
from app.modules.platform.lists import GRADE_CODES


async def add_head(
    db: AsyncSession, org_id: uuid.UUID, body: HeadIn, actor_id: uuid.UUID | None
) -> FeeHead:
    row = FeeHead(
        id=uuid7(),
        org_id=org_id,
        school_id=body.school_id,
        code=body.code,
        name=body.name,
        kind=body.kind,
        refundable=body.refundable,
        one_time=body.one_time,
        taxable=body.taxable,
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict("A head with that code exists", code="fees.head_exists") from exc
    await audit(
        db,
        "fees.head.created",
        target_type="fee_head",
        target_id=row.id,
        changes={"code": body.code, "kind": body.kind},
    )
    return row


async def _check(db: AsyncSession, year: AcademicYear, body: StructureIn) -> None:
    bad = [g for g in body.grade_levels if g not in GRADE_CODES]
    if bad:
        raise ValidationFailed(f"Unknown grades: {', '.join(bad)}", code="academic.grade")
    by_weight = [i.weight is not None for i in body.instalments]
    if any(by_weight) and not all(by_weight):
        raise ValidationFailed(
            "Give every instalment a weight, or every one a percent", code="fees.instalment_share"
        )
    if not any(by_weight):
        if any(i.percent is None for i in body.instalments):
            raise ValidationFailed("Give every instalment its share", code="fees.instalment_share")
        if sum(i.percent or 0 for i in body.instalments) != 100:
            raise ValidationFailed(
                "Instalment shares must add up to 100%", code="fees.instalment_total"
            )
    for i in body.instalments:
        if not year.start_date <= i.due_on <= year.end_date:
            raise ValidationFailed(
                f"{i.label} falls outside the year", code="fees.instalment_dates"
            )
    heads = {
        h.id: h
        for h in (
            await db.execute(
                select(FeeHead).where(FeeHead.id.in_([ln.head_id for ln in body.lines]))
            )
        ).scalars()
    }
    for ln in body.lines:
        h = heads.get(ln.head_id)
        if h is None or h.school_id != year.school_id or not h.active:
            raise ValidationFailed(
                "Every line needs an active head of this school", code="fees.head"
            )
    if len({ln.head_id for ln in body.lines}) != len(body.lines):
        raise ValidationFailed("Each head appears once", code="fees.head_twice")
    if body.late_fee and body.late_fee.cap < body.late_fee.amount:
        raise ValidationFailed("The late fee cap can't be below one charge", code="fees.late_cap")


async def _write_parts(db: AsyncSession, row: FeeStructure, body: StructureIn) -> None:
    for model in (FeeStructureLine, FeeInstalment, LateFeeRule):
        await db.execute(delete(model).where(model.structure_id == row.id))
    for ln in body.lines:
        db.add(
            FeeStructureLine(
                id=uuid7(),
                org_id=row.org_id,
                school_id=row.school_id,
                structure_id=row.id,
                head_id=ln.head_id,
                amount=ln.amount,
            )
        )
    weights = [i.weight if i.weight is not None else (i.percent or 0) for i in body.instalments]
    total = sum(weights) or 1
    shown = {id(i): w * 100 // total for i, w in zip(body.instalments, weights, strict=True)}
    weight_of = {id(i): w for i, w in zip(body.instalments, weights, strict=True)}
    for n, i in enumerate(sorted(body.instalments, key=lambda x: x.due_on), start=1):
        db.add(
            FeeInstalment(
                id=uuid7(),
                org_id=row.org_id,
                school_id=row.school_id,
                structure_id=row.id,
                position=n,
                label=i.label,
                due_on=i.due_on,
                percent=i.percent if i.percent is not None else shown[id(i)],
                weight=weight_of[id(i)],
            )
        )
    if body.late_fee:
        db.add(
            LateFeeRule(
                id=uuid7(),
                org_id=row.org_id,
                school_id=row.school_id,
                structure_id=row.id,
                **body.late_fee.model_dump(),
            )
        )
    await db.flush()


async def create(db: AsyncSession, body: StructureIn, actor_id: uuid.UUID | None) -> FeeStructure:
    year = await db.get(AcademicYear, body.year_id)
    if year is None:
        raise NotFound(code="academic.year_not_found")
    await _check(db, year, body)
    row = FeeStructure(
        id=uuid7(),
        org_id=year.org_id,
        school_id=year.school_id,
        year_id=year.id,
        name=body.name,
        grade_levels=body.grade_levels,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await _write_parts(db, row, body)
    await audit(
        db,
        "fees.structure.created",
        target_type="fee_structure",
        target_id=row.id,
        changes={"grades": body.grade_levels},
    )
    return row


async def replace(db: AsyncSession, row: FeeStructure, body: StructureIn) -> FeeStructure:
    if row.status != "draft":
        raise Conflict(
            "An approved structure is locked; draft a new one", code="fees.structure_locked"
        )
    year = await db.get(AcademicYear, row.year_id)
    assert year is not None
    await _check(db, year, body)
    was = await _comparable(db, row)
    row.name, row.grade_levels = body.name, body.grade_levels
    await _write_parts(db, row, body)
    await db.flush()
    await audit(
        db,
        "fees.structure.updated",
        target_type="fee_structure",
        target_id=row.id,
        school_id=row.school_id,
        changes=diff(was, await _comparable(db, row), sensitive=()),
    )
    return row


async def _comparable(db: AsyncSession, row: FeeStructure) -> dict[str, Any]:
    """The structure as its screen shows it, without ids that change on every save."""
    out = await parts(db, row)
    return {k: _strip_ids(v) for k, v in out.items() if k not in ("id", "status", "updated_at")}


def _strip_ids(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _strip_ids(x) for k, x in v.items() if k != "id"}
    if isinstance(v, list):
        return [_strip_ids(x) for x in v]
    return v


async def approve(
    db: AsyncSession, row: FeeStructure, reference: str, on: date | None, actor_id: uuid.UUID | None
) -> FeeStructure:
    if row.status != "draft":
        raise Conflict("Already approved", code="fees.structure_locked")
    others = (
        (
            await db.execute(
                select(FeeStructure).where(
                    FeeStructure.year_id == row.year_id,
                    FeeStructure.status == "approved",
                    FeeStructure.id != row.id,
                )
            )
        )
        .scalars()
        .all()
    )
    clash = sorted({g for o in others for g in o.grade_levels} & set(row.grade_levels))
    if clash:
        raise Conflict(
            f"Another approved structure already covers {', '.join(clash)}",
            code="fees.structure_overlap",
        )
    row.status, row.approval_reference = "approved", reference
    row.approved_on, row.approved_by = on or school_today(), actor_id
    await db.flush()
    await audit(
        db,
        "fees.structure.approved",
        target_type="fee_structure",
        target_id=row.id,
        changes={"reference": reference},
    )
    return row


async def get(db: AsyncSession, structure_id: uuid.UUID) -> FeeStructure:
    row = await db.get(FeeStructure, structure_id)
    if row is None:
        raise NotFound(code="record.not_found")
    return row


async def for_grade(db: AsyncSession, year_id: uuid.UUID, grade: str) -> FeeStructure | None:
    rows = (
        await db.execute(
            select(FeeStructure).where(
                FeeStructure.year_id == year_id, FeeStructure.status == "approved"
            )
        )
    ).scalars()
    return next((r for r in rows if grade in r.grade_levels), None)


async def parts(db: AsyncSession, row: FeeStructure) -> dict[str, Any]:
    lines = (
        await db.execute(
            select(FeeStructureLine, FeeHead)
            .join(FeeHead, FeeHead.id == FeeStructureLine.head_id)
            .where(FeeStructureLine.structure_id == row.id)
            .order_by(FeeHead.code)
        )
    ).all()
    inst = list(
        (
            await db.execute(
                select(FeeInstalment)
                .where(FeeInstalment.structure_id == row.id)
                .order_by(FeeInstalment.position)
            )
        ).scalars()
    )
    by_percent = sum(i.weight for i in inst) == 100 and all(i.weight == i.percent for i in inst)
    late = (
        await db.execute(select(LateFeeRule).where(LateFeeRule.structure_id == row.id))
    ).scalar_one_or_none()
    return {
        "id": str(row.id),
        "year_id": str(row.year_id),
        "name": row.name,
        "grade_levels": row.grade_levels,
        "status": row.status,
        "approval_reference": row.approval_reference,
        "approved_on": row.approved_on.isoformat() if row.approved_on else None,
        "lines": [
            {
                "head_id": str(h.id),
                "code": h.code,
                "kind": h.kind,
                "one_time": h.one_time,
                "amount": ln.amount,
            }
            for ln, h in lines
        ],
        "total": sum(ln.amount for ln, _ in lines),
        "instalments": [
            {
                "id": str(i.id),
                "position": i.position,
                "label": i.label,
                "due_on": i.due_on.isoformat(),
                "percent": i.percent,
                "weight": i.weight,
            }
            for i in inst
        ],
        # "percent": shares in whole percents; "weight": shares by weight, e.g. equal months
        "split": "percent" if by_percent else "weight",
        "late_fee": None
        if late is None
        else {
            "grace_days": late.grace_days,
            "kind": late.kind,
            "amount": late.amount,
            "cap": late.cap,
        },
    }


def head_out(h: FeeHead) -> dict[str, Any]:
    return {
        "id": str(h.id),
        "code": h.code,
        "name": h.name,
        "kind": h.kind,
        "refundable": h.refundable,
        "one_time": h.one_time,
        "taxable": h.taxable,
        "active": h.active,
    }
