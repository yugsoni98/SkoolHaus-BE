"""The seeded random draw. Anyone with the entrants and the seed can rerun it and get the same
order: each entrant's place is set by SHA-256 of the seed and their application id."""

import hashlib
import secrets
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.admissions import service
from app.modules.admissions.models import AdmissionCycle, Application, SeatDraw, SeatPlan
from app.modules.audit.writer import audit
from app.modules.people.settings import AdmissionsSettings

METHOD_VERSION = 1


def order(seed: str, entrants: list[str]) -> list[str]:
    return sorted(entrants, key=lambda e: hashlib.sha256(f"{seed}:{e}".encode()).hexdigest())


def digest(result: list[str]) -> str:
    return hashlib.sha256(",".join(result).encode()).hexdigest()


async def run(
    db: AsyncSession,
    cycle: AdmissionCycle,
    grade: str,
    pool: str,
    seed: str | None,
    s: AdmissionsSettings,
    actor_id: uuid.UUID | None,
) -> SeatDraw:
    plan = (
        await db.execute(
            select(SeatPlan).where(SeatPlan.cycle_id == cycle.id, SeatPlan.grade_level == grade)
        )
    ).scalar_one_or_none()
    if plan is None:
        raise ValidationFailed("There's no seat plan for that class", code="admissions.no_plan")
    apps = list(
        (
            await db.execute(
                select(Application)
                .where(
                    Application.cycle_id == cycle.id,
                    Application.grade_level == grade,
                    Application.pool == pool,
                    Application.status == "verified",
                )
                .order_by(Application.application_number)
                .with_for_update()
            )
        ).scalars()
    )
    if not apps:
        raise ValidationFailed(
            "No verified applications to draw from", code="admissions.draw_empty"
        )
    seed = seed or secrets.token_hex(16)
    entrants = [str(a.id) for a in apps]
    result = order(seed, entrants)
    row = SeatDraw(
        id=uuid7(),
        org_id=cycle.org_id,
        school_id=cycle.school_id,
        cycle_id=cycle.id,
        grade_level=grade,
        pool=pool,
        seed=seed,
        method_version=METHOD_VERSION,
        entrants=entrants,
        result=result,
        result_hash=digest(result),
        ran_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "The draw for this class and pool has already run", code="admissions.draw_done"
        ) from exc
    by_id = {str(a.id): a for a in apps}
    for rank, app_id in enumerate(result, start=1):
        app = by_id[app_id]
        app.priority = {**app.priority, "draw_rank": rank}
        free = await service._seat_free(db, app)
        await service.move(
            db, app, "offered" if free else "waitlisted", f"Draw rank {rank}", s, actor_id
        )
    await audit(
        db,
        "admissions.draw.run",
        target_type="admission_cycle",
        target_id=cycle.id,
        changes={
            "grade_level": grade,
            "pool": pool,
            "seed": seed,
            "entrants": len(entrants),
            "result_hash": row.result_hash,
        },
    )
    return row


async def verify(db: AsyncSession, draw_id: uuid.UUID) -> dict[str, Any]:
    row = await db.get(SeatDraw, draw_id)
    if row is None:
        raise NotFound(code="record.not_found")
    again = order(row.seed, list(row.entrants))
    return {
        "matches": again == row.result and digest(again) == row.result_hash,
        "seed": row.seed,
        "method_version": row.method_version,
        "entrants": len(row.entrants),
        "result_hash": row.result_hash,
    }


def draw_out(row: SeatDraw) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "grade_level": row.grade_level,
        "pool": row.pool,
        "seed": row.seed,
        "method_version": row.method_version,
        "result": row.result,
        "result_hash": row.result_hash,
    }
