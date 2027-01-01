"""Background jobs that failed for good (dead letters), for the SkoolHaus team: see them,
retry them or dismiss them. Each retry and dismissal goes into the team's activity log and
into the organisation's own audit log."""

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.tenant import apply_tenant
from app.core.events.models import DeadLetter, OutboxEvent
from app.core.http.errors import Conflict, NotFound
from app.core.logging import mask_text
from app.modules.platform_ops.console import record
from app.modules.platform_ops.models import PlatformOperator, PlatformTenant

State = Literal["open", "retried", "dismissed", "all"]


def _state(dl: DeadLetter) -> str:
    if dl.dismissed_at is not None:
        return "dismissed"
    if dl.replayed_at is not None:
        return "retried"
    return "open"


async def list_failed(db: AsyncSession, state: State = "open", limit: int = 200) -> dict[str, Any]:
    await apply_tenant(db, None)
    stmt = (
        select(DeadLetter, OutboxEvent.name, PlatformTenant.name, PlatformOperator.email)
        .outerjoin(OutboxEvent, OutboxEvent.id == DeadLetter.event_id)
        .outerjoin(PlatformTenant, PlatformTenant.org_id == DeadLetter.org_id)
        .outerjoin(PlatformOperator, PlatformOperator.id == DeadLetter.handled_by)
        .order_by(DeadLetter.failed_at.desc())
        .limit(min(max(limit, 1), 500))
    )
    if state == "open":
        stmt = stmt.where(DeadLetter.replayed_at.is_(None), DeadLetter.dismissed_at.is_(None))
    elif state == "retried":
        stmt = stmt.where(DeadLetter.replayed_at.is_not(None))
    elif state == "dismissed":
        stmt = stmt.where(DeadLetter.dismissed_at.is_not(None))
    open_count = (
        await db.execute(
            select(func.count()).where(
                DeadLetter.replayed_at.is_(None), DeadLetter.dismissed_at.is_(None)
            )
        )
    ).scalar_one()
    items = [
        {
            "id": str(dl.id),
            "task": dl.task,
            "event": event_name,
            "event_id": str(dl.event_id) if dl.event_id else None,
            "org_id": str(dl.org_id) if dl.org_id else None,
            "org_name": org_name,
            # Error texts can quote a phone number or an email address.
            "error": mask_text(dl.error[:1000]),
            "failed_at": dl.failed_at.isoformat(),
            "retried_at": dl.replayed_at.isoformat() if dl.replayed_at else None,
            "dismissed_at": dl.dismissed_at.isoformat() if dl.dismissed_at else None,
            "handled_by": handled_by,
            "note": dl.note,
            "state": _state(dl),
            "can_retry": dl.event_id is not None and _state(dl) == "open",
        }
        for dl, event_name, org_name, handled_by in (await db.execute(stmt)).all()
    ]
    return {"items": items, "open": open_count}


async def _open_letter(db: AsyncSession, dl_id: uuid.UUID) -> DeadLetter:
    await apply_tenant(db, None)
    dl = (
        await db.execute(select(DeadLetter).where(DeadLetter.id == dl_id).with_for_update())
    ).scalar_one_or_none()
    if dl is None:
        raise NotFound(code="ops.failed_job_not_found")
    if _state(dl) != "open":
        raise Conflict(f"This job was already {_state(dl)}", code="ops.failed_job_handled")
    return dl


async def retry(
    db: AsyncSession, op: PlatformOperator, dl_id: uuid.UUID, note: str | None
) -> dict[str, Any]:
    """Put the job's event back in the queue. Handlers that already ran skip it; only the
    one that failed runs again."""
    dl = await _open_letter(db, dl_id)
    if dl.event_id is None:
        raise Conflict("This job can't be run again", code="ops.failed_job_no_event")
    await db.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id == dl.event_id)
        .values(status="pending", available_at=datetime.now(UTC), last_error=None)
    )
    dl.replayed_at = datetime.now(UTC)
    dl.handled_by = op.id
    dl.note = note
    await db.flush()
    await record(
        db,
        op,
        "platform.failed_job.retried",
        org_id=dl.org_id,
        target_type="failed_job",
        target_id=dl.id,
        details={"task": dl.task, **({"note": note} if note else {})},
    )
    await apply_tenant(db, None)
    return {"id": str(dl.id), "state": "retried"}


async def dismiss(
    db: AsyncSession, op: PlatformOperator, dl_id: uuid.UUID, note: str
) -> dict[str, Any]:
    dl = await _open_letter(db, dl_id)
    dl.dismissed_at = datetime.now(UTC)
    dl.handled_by = op.id
    dl.note = note
    await db.flush()
    await record(
        db,
        op,
        "platform.failed_job.dismissed",
        org_id=dl.org_id,
        target_type="failed_job",
        target_id=dl.id,
        details={"task": dl.task, "note": note},
    )
    await apply_tenant(db, None)
    return {"id": str(dl.id), "state": "dismissed"}
