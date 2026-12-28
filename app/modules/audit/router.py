"""/api/v1/audit/events: the organisation's audit log. Reading it is itself audited."""

import base64
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import text

from app.core.http.deps import TenantDB
from app.core.http.errors import ValidationFailed
from app.modules.access.actor import CurrentActor, require
from app.modules.audit.writer import audit

router = APIRouter()


class AuditEventOut(BaseModel):
    id: uuid.UUID
    occurred_at: datetime
    seq: int
    actor_account_id: uuid.UUID | None
    actor_kind: str
    impersonated_by: uuid.UUID | None
    action: str
    target_type: str | None
    target_id: str | None
    changes: dict[str, Any]
    ip: str | None
    request_id: str | None


class AuditPage(BaseModel):
    items: list[AuditEventOut]
    next_cursor: str | None


def _cursor(seq: int) -> str:
    return base64.urlsafe_b64encode(str(seq).encode()).decode()


def _uncursor(c: str) -> int:
    try:
        return int(base64.urlsafe_b64decode(c.encode()).decode())
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationFailed("cursor is not valid") from exc


@router.get("/events", response_model=AuditPage, dependencies=[require("audit.event.read")])
async def list_events(
    actor: CurrentActor,
    db: TenantDB,
    actor_account_id: uuid.UUID | None = None,
    action: str | None = Query(None, max_length=80),
    target_type: str | None = Query(None, max_length=40),
    target_id: str | None = Query(None, max_length=64),
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> AuditPage:
    where, params = ["org_id = :org"], {"org": actor.org_id, "n": limit + 1}
    filters: dict[str, Any] = {
        "actor_account_id": actor_account_id,
        "action": action,
        "target_type": target_type,
        "target_id": target_id,
    }
    for col, value in filters.items():
        if value is not None:
            where.append(f"{col} = :{col}")
            params[col] = value
    if since:
        where.append("occurred_at >= :since")
        params["since"] = since
    if until:
        where.append("occurred_at < :until")
        params["until"] = until
    if cursor:
        where.append("seq < :before")
        params["before"] = _uncursor(cursor)
    sql = f"SELECT * FROM audit_event WHERE {' AND '.join(where)} ORDER BY seq DESC LIMIT :n"  # noqa: S608
    rows = (await db.execute(text(sql), params)).mappings().all()
    items = [AuditEventOut.model_validate(dict(r)) for r in rows[:limit]]
    next_cursor = _cursor(items[-1].seq) if len(rows) > limit else None
    await audit(
        db,
        "audit.events.read",
        changes={
            "filters": {
                k: str(v)
                for k, v in {**filters, "since": since, "until": until}.items()
                if v is not None
            }
        },
    )
    return AuditPage(items=items, next_cursor=next_cursor)
