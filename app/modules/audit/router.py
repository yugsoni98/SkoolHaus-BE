"""/api/v1/audit/events: the organisation's audit log, with search, paging and a CSV
download. Reading it is itself audited.

People who read the log for some schools only (a principal) see the rows of those schools;
rows with no school (organisation-wide changes) are for organisation-wide readers."""

import base64
import json
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csvout import to_csv
from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound, ValidationFailed
from app.modules.access.actor import Actor, CurrentActor, require
from app.modules.audit.writer import audit, audit_download

router = APIRouter()
READ = "audit.event.read"
EXPORT_MAX = 5000


class AuditEventOut(BaseModel):
    id: uuid.UUID
    occurred_at: datetime
    seq: int
    actor_account_id: uuid.UUID | None
    actor_name: str | None = None
    actor_kind: str
    impersonated_by: uuid.UUID | None
    action: str
    target_type: str | None
    target_id: str | None
    school_id: uuid.UUID | None = None
    changes: dict[str, Any]
    ip: str | None
    user_agent: str | None = None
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


def _like(value: str) -> str:
    """A LIKE pattern that matches the text as written, % and _ included."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Filters(BaseModel):
    actor_account_id: uuid.UUID | None = None
    action: str | None = None
    action_prefix: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    school_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None
    q: str | None = None

    def used(self) -> dict[str, str]:
        return {k: str(v) for k, v in self.model_dump().items() if v is not None}


def _filters(
    actor_account_id: uuid.UUID | None = None,
    action: str | None = Query(None, max_length=80),
    action_prefix: str | None = Query(None, max_length=80),
    target_type: str | None = Query(None, max_length=40),
    target_id: str | None = Query(None, max_length=64),
    school_id: uuid.UUID | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    q: str | None = Query(None, max_length=80),
) -> Filters:
    return Filters(
        actor_account_id=actor_account_id,
        action=action,
        action_prefix=action_prefix,
        target_type=target_type,
        target_id=target_id,
        school_id=school_id,
        since=since,
        until=until,
        q=(q or "").strip() or None,
    )


Search = Annotated[Filters, Depends(_filters)]


def _where(actor: Actor, f: Filters) -> tuple[list[str], dict[str, Any]]:
    where: list[str] = ["org_id = :org"]
    params: dict[str, Any] = {"org": actor.org_id}
    scope = actor.scope_for(READ)
    if not scope.org:
        if f.school_id is not None and f.school_id not in scope.schools:
            raise NotFound(code="record.not_found")
        where.append("school_id = ANY(CAST(:mine AS uuid[]))")
        params["mine"] = [str(s) for s in scope.schools]
    exact: dict[str, Any] = {
        "actor_account_id": f.actor_account_id,
        "action": f.action,
        "target_type": f.target_type,
        "target_id": f.target_id,
        "school_id": f.school_id,
    }
    for col, value in exact.items():
        if value is not None:
            where.append(f"{col} = :{col}")
            params[col] = value
    if f.action_prefix:
        where.append("action LIKE :prefix ESCAPE '\\'")
        params["prefix"] = _like(f.action_prefix) + "%"
    if f.since:
        where.append("occurred_at >= :since")
        params["since"] = f.since
    if f.until:
        where.append("occurred_at < :until")
        params["until"] = f.until
    if f.q:
        where.append(
            "(action ILIKE :q ESCAPE '\\' OR target_type ILIKE :q ESCAPE '\\' "
            "OR target_id ILIKE :q ESCAPE '\\')"
        )
        params["q"] = "%" + _like(f.q) + "%"
    return where, params


async def _names(db: TenantDB, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    from app.modules.identity.models import Person, UserAccount

    if not ids:
        return {}
    rows = await db.execute(
        select(UserAccount.id, Person.first_name, Person.middle_name, Person.last_name)
        .join(Person, Person.id == UserAccount.person_id)
        .where(UserAccount.id.in_(ids))
    )
    return {aid: " ".join(p for p in (a, b, c) if p) for aid, a, b, c in rows.all()}


async def _search(
    db: TenantDB, actor: Actor, f: Filters, cursor: str | None, limit: int
) -> tuple[list[AuditEventOut], bool]:
    where, params = _where(actor, f)
    if cursor:
        where.append("seq < :before")
        params["before"] = _uncursor(cursor)
    params["n"] = limit + 1
    sql = f"SELECT * FROM audit_event WHERE {' AND '.join(where)} ORDER BY seq DESC LIMIT :n"  # noqa: S608
    rows = [dict(r) for r in (await db.execute(text(sql), params)).mappings().all()]
    names = await _names(db, {r["actor_account_id"] for r in rows if r["actor_account_id"]})
    items = [
        AuditEventOut.model_validate({**r, "actor_name": names.get(r["actor_account_id"])})
        for r in rows[:limit]
    ]
    return items, len(rows) > limit


@router.get("/events", response_model=AuditPage, dependencies=[require(READ)])
async def list_events(
    actor: CurrentActor,
    db: TenantDB,
    f: Search,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> AuditPage:
    items, more = await _search(db, actor, f, cursor, limit)
    await audit(db, "audit.events.read", changes={"filters": f.used()})
    return AuditPage(items=items, next_cursor=_cursor(items[-1].seq) if more else None)


EXPORT_HEADER = [
    "When (UTC)",
    "Seq",
    "Who",
    "Account id",
    "Kind",
    "Supported by",
    "Action",
    "Target type",
    "Target id",
    "School id",
    "Changes",
    "IP",
    "Request id",
]


async def events_file(
    db: AsyncSession, actor: Actor, f: Filters, limit: int
) -> tuple[bytes, int, bool]:
    """The rows the filters find, newest first, as CSV, audited as a download."""
    items, more = await _search(db, actor, f, None, limit)
    rows = [
        [
            i.occurred_at.isoformat(),
            i.seq,
            i.actor_name or "",
            str(i.actor_account_id or ""),
            i.actor_kind,
            str(i.impersonated_by or ""),
            i.action,
            i.target_type or "",
            i.target_id or "",
            str(i.school_id or ""),
            json.dumps(i.changes, ensure_ascii=False, sort_keys=True),
            i.ip or "",
            i.request_id or "",
        ]
        for i in items
    ]
    await audit_download(
        db,
        "audit.events",
        fmt="csv",
        rows=len(rows),
        school_id=f.school_id,
        details={"filters": f.used(), "cut_at_limit": more},
    )
    return to_csv(EXPORT_HEADER, rows).encode("utf-8-sig"), len(rows), more


@router.get("/events/export", dependencies=[require(READ)])
async def export_events(
    actor: CurrentActor,
    db: TenantDB,
    f: Search,
    response: Response,
    format: Literal["csv"] = "csv",
    background: bool = False,
) -> Any:
    """The rows the same filters find, newest first, as CSV: up to 5,000 rows here, or up
    to 50,000 with background=true, where a job makes the file (202)."""
    if background:
        from app.modules.access import job_actor
        from app.modules.audit import jobs as audit_jobs

        _where(actor, f)  # a school outside this person's reach is refused now
        params = {"filters": f.model_dump(mode="json")}
        return await job_actor.start(db, actor, response, audit_jobs.EXPORT, params, f.school_id)
    data, _rows, _more = await events_file(db, actor, f, EXPORT_MAX)
    return Response(
        data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'},
    )
