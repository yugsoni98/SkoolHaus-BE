"""/api/v1/comms: templates, providers, the message log, usage, and notices."""

import uuid
from datetime import UTC, date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.crypto import encrypt_field
from app.core.db.ids import uuid7
from app.core.http.deps import TenantDB
from app.core.http.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import SchoolClass, Section
from app.modules.access import job_actor
from app.modules.access.actor import Actor, CurrentActor, not_during_support, require
from app.modules.audit.writer import audit
from app.modules.comms import background as comms_jobs
from app.modules.comms import notices, sender, templates
from app.modules.comms.adapters import ADAPTERS
from app.modules.comms.models import CommsProvider, Message, MessageTemplate, Notice
from app.modules.comms.settings import CommsSettings
from app.modules.platform import settings_store

router = APIRouter()
TPL, MSG, USE = "comms.template.manage", "comms.message.read", "comms.usage.read"
N_R, N_P, PROV = "comms.notice.read", "comms.notice.publish", "comms.provider.manage"
Channel = Literal["push", "whatsapp", "sms", "email"]


def _school(actor: Actor, code: str, school_id: uuid.UUID) -> None:
    if not actor.scope_for(code).covers_school(school_id):
        raise NotFound(code="record.not_found")


async def comms_settings(
    request: Request, db: TenantDB, actor: Actor, school_id: uuid.UUID
) -> CommsSettings:
    s: CommsSettings = await settings_store.read(
        db, request.app.state.registry, actor.org_id, school_id, "comms"
    )
    return s


# Templates ------------------------------------------------------------------------------


class TemplateIn(BaseModel):
    school_id: uuid.UUID | None = None
    key: str = Field(
        pattern="^(absence_alert|fee_due|fee_overdue|payment_receipt|notice|results_published)$"
    )
    channel: Channel
    language: str = Field(pattern="^[a-z]{2}(-[A-Z]{2})?$")
    subject: str | None = Field(default=None, max_length=150)
    body: str = Field(min_length=3, max_length=1000)
    dlt_template_id: str | None = Field(default=None, pattern=r"^\d{10,25}$")
    sender: str | None = Field(default=None, pattern=r"^[A-Z0-9]{3,11}$")
    whatsapp_name: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,80}$")
    whatsapp_language: str | None = Field(default=None, max_length=10)
    category: Literal["utility", "marketing"] = "utility"


class PreviewIn(BaseModel):
    channel: Channel
    body: str = Field(max_length=1000)
    values: dict[str, str] = Field(default_factory=dict)


@router.get("/templates", dependencies=[require(TPL)])
async def list_templates(
    actor: CurrentActor, db: TenantDB, school_id: uuid.UUID | None = None
) -> dict[str, object]:
    stmt = select(MessageTemplate)
    if school_id is not None:
        _school(actor, TPL, school_id)
        stmt = stmt.where(
            (MessageTemplate.school_id == school_id) | MessageTemplate.school_id.is_(None)
        )
    rows = (
        await db.execute(
            stmt.order_by(MessageTemplate.key, MessageTemplate.channel, MessageTemplate.language)
        )
    ).scalars()
    built_in = [
        {"key": k, "language": lang, "subject": v[0], "body": v[1], "values": templates.names(v[1])}
        for (k, lang), v in templates.BUILT_IN.items()
    ]
    return {"items": [templates.template_out(t) for t in rows], "built_in": built_in}


@router.put("/templates", dependencies=[require(TPL)])
async def save_template(body: TemplateIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    from sqlalchemy.dialects.postgresql import insert

    not_during_support(actor)
    if body.school_id is not None:
        _school(actor, TPL, body.school_id)
    elif not actor.scope_for(TPL).org:
        raise NotFound(code="record.not_found")
    templates.check(body.channel, body.body, body.dlt_template_id, body.whatsapp_name)
    values = body.model_dump()
    ins = insert(MessageTemplate).values(
        id=uuid7(), org_id=actor.org_id, status="approved", created_by=actor.account_id, **values
    )
    keep = {
        k: ins.excluded[k]
        for k in (
            "subject",
            "body",
            "dlt_template_id",
            "sender",
            "whatsapp_name",
            "whatsapp_language",
            "category",
        )
    }
    tid = (
        await db.execute(
            ins.on_conflict_do_update(
                index_elements=["org_id", "school_id", "key", "channel", "language"],
                set_={**keep, "updated_by": actor.account_id, "updated_at": func.now()},
            ).returning(MessageTemplate.id)
        )
    ).scalar_one()
    row = await db.get(MessageTemplate, tid)
    assert row is not None
    await db.refresh(row)
    await audit(
        db,
        "comms.template.saved",
        target_type="message_template",
        target_id=tid,
        changes={"key": body.key, "channel": body.channel, "language": body.language},
    )
    return templates.template_out(row)


@router.post("/templates/preview", dependencies=[require(TPL)])
async def preview(body: PreviewIn) -> dict[str, Any]:
    names = templates.names(body.body)
    return {
        "text": templates.render(body.body, body.values, body.channel),
        "values": names,
        "missing": [n for n in names if n not in body.values],
        "dlt_text": templates.dlt_text(body.body) if body.channel == "sms" else None,
        "whatsapp_parameters": templates.positional(body.body, body.values),
    }


# Providers ------------------------------------------------------------------------------


class ProviderIn(BaseModel):
    school_id: uuid.UUID
    channel: Channel
    provider: str = Field(pattern="^(fake|meta|test)$")
    config: dict[str, str] = Field(default_factory=dict)
    secret: dict[str, str] = Field(default_factory=dict)
    active: bool = True


@router.put("/providers", dependencies=[require(PROV)])
async def save_provider(body: ProviderIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """A school's own sending account. Secrets are stored encrypted and never shown."""
    not_during_support(actor)
    _school(actor, PROV, body.school_id)
    if (body.channel, body.provider) not in ADAPTERS:
        raise ValidationFailed("No such provider for this channel", code="comms.provider")
    if body.provider in ("test", "fake") and get_settings().is_deployed:
        raise ValidationFailed("Test mode is not allowed on a live system", code="comms.test_live")
    row = (
        await db.execute(
            select(CommsProvider).where(
                CommsProvider.school_id == body.school_id, CommsProvider.channel == body.channel
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = CommsProvider(
            id=uuid7(),
            org_id=actor.org_id,
            school_id=body.school_id,
            channel=body.channel,
            provider=body.provider,
            created_by=actor.account_id,
        )
        db.add(row)
    row.provider, row.config, row.active = body.provider, body.config, body.active
    if body.secret:
        row.secret = sender.seal(body.secret)
    await db.flush()
    await audit(
        db,
        "comms.provider.saved",
        target_type="school",
        target_id=body.school_id,
        changes={"channel": body.channel, "provider": body.provider, "active": body.active},
    )
    return _provider_out(row, actor.org_id)


def _provider_out(row: CommsProvider, org_id: uuid.UUID) -> dict[str, Any]:
    return {
        "school_id": str(row.school_id),
        "channel": row.channel,
        "provider": row.provider,
        "config": row.config,
        "active": row.active,
        "secret": "saved" if row.secret else None,
        "webhook_path": f"/api/v1/comms/webhooks/whatsapp/{org_id}"
        if row.channel == "whatsapp"
        else None,
    }


@router.get("/providers", dependencies=[require(PROV)])
async def list_providers(school_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    """Each channel's sending account for the school. Secrets are never returned."""
    _school(actor, PROV, school_id)
    rows = await db.execute(
        select(CommsProvider)
        .where(CommsProvider.school_id == school_id)
        .order_by(CommsProvider.channel)
    )
    return {
        "items": [_provider_out(r, actor.org_id) for r in rows.scalars()],
        "test_mode_allowed": not get_settings().is_deployed,
    }


class TestSendIn(BaseModel):
    school_id: uuid.UUID
    channel: Literal["sms", "whatsapp"]
    to: str = Field(pattern=r"^\+?[0-9]{10,15}$")
    key: Literal[
        "absence_alert", "fee_due", "fee_overdue", "payment_receipt", "notice", "results_published"
    ]
    language: str = Field(default="en", pattern="^[a-z]{2}(-[A-Z]{2})?$")
    values: dict[str, str] = Field(default_factory=dict)


@router.post("/test-send", status_code=201, dependencies=[require(PROV)])
async def test_send(
    body: TestSendIn, request: Request, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Runs one template through a channel in test mode. Only allowed while that channel's
    provider is the test one, so nothing can reach a real phone from here."""
    not_during_support(actor)
    _school(actor, PROV, body.school_id)
    prov = (await sender.providers(db, body.school_id)).get(body.channel)
    if prov is None or prov.provider != "test":
        raise Conflict("Switch this channel to test mode first", code="comms.not_test")
    tpl = await templates.resolve(
        db, actor.org_id, body.school_id, body.key, body.channel, [body.language]
    )
    if tpl is None:
        raise NotFound("No approved template for this message", code="comms.no_template")
    m = Message(
        id=uuid7(),
        org_id=actor.org_id,
        school_id=body.school_id,
        key=body.key,
        account_id=actor.account_id,
        channel=body.channel,
        provider="test",
        address=encrypt_field(body.to, sender.PURPOSE),
        language=tpl.language,
        body=templates.render(tpl.body, body.values, body.channel),
        variables=body.values,
        status="queued",
        created_by=actor.account_id,
    )
    db.add(m)
    await db.flush()
    await sender.deliver(db, m, await comms_settings(request, db, actor, body.school_id))
    await audit(
        db,
        "comms.test_send",
        target_type="school",
        target_id=body.school_id,
        changes={"channel": body.channel, "key": body.key, "status": m.status},
    )
    return sender.message_out(m)


# Log and usage --------------------------------------------------------------------------


@router.get("/messages", dependencies=[require(MSG)])
async def list_messages(
    school_id: uuid.UUID,
    actor: CurrentActor,
    db: TenantDB,
    student_id: uuid.UUID | None = None,
    status: str | None = Query(None, max_length=20),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, object]:
    _school(actor, MSG, school_id)
    stmt = select(Message).where(Message.school_id == school_id)
    if student_id:
        stmt = stmt.where(Message.student_id == student_id)
    if status:
        stmt = stmt.where(Message.status == status)
    rows = await db.execute(stmt.order_by(Message.created_at.desc()).limit(min(limit, 500)))
    return {"items": [sender.message_out(m) for m in rows.scalars()]}


@router.get("/usage", dependencies=[require(USE)])
async def usage(
    school_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    month: str | None = Query(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
) -> dict[str, Any]:
    _school(actor, USE, school_id)
    now = datetime.now(sender.IST)
    m = date.fromisoformat(f"{month}-01") if month else now.date().replace(day=1)
    start = datetime(m.year, m.month, 1, tzinfo=sender.IST)
    end = datetime(m.year + m.month // 12, m.month % 12 + 1, 1, tzinfo=sender.IST)
    rows = (
        await db.execute(
            select(
                Message.channel,
                Message.status,
                func.count(),
                func.coalesce(func.sum(Message.cost), 0),
            )
            .where(
                Message.school_id == school_id,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Message.channel, Message.status)
        )
    ).all()
    cfg = await comms_settings(request, db, actor, school_id)
    by: dict[str, dict[str, int]] = {}
    for ch, st, n, cost in rows:
        d = by.setdefault(ch, {"cost": 0})
        d[st] = int(n)
        d["cost"] += int(cost)
    spent = sum(d["cost"] for d in by.values())
    return {
        "month": m.strftime("%Y-%m"),
        "channels": by,
        "cost": spent,
        "cap": cfg.monthly_cap,
        "cap_reached": cfg.monthly_cap is not None and spent >= cfg.monthly_cap,
    }


# Notices --------------------------------------------------------------------------------


NoticeChannel = Literal["push", "whatsapp", "sms"]


def _app_only() -> list[NoticeChannel]:
    return ["push"]


class NoticeIn(BaseModel):
    school_id: uuid.UUID
    title: dict[str, str]
    body: dict[str, str]
    audience: Literal["school", "classes", "sections", "staff"]
    class_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    section_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    needs_ack: bool = False
    # App push by default. With SMS or WhatsApp too, parents without the app get a text.
    channels: list[NoticeChannel] = Field(default_factory=_app_only, min_length=1)


class NoticeEditIn(BaseModel):
    title: dict[str, str] | None = None
    body: dict[str, str] | None = None
    audience: Literal["school", "classes", "sections", "staff"] | None = None
    class_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    section_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    needs_ack: bool | None = None
    channels: list[NoticeChannel] | None = Field(default=None, min_length=1)


async def _can_publish(db: TenantDB, actor: Actor, body: NoticeIn | Notice) -> None:
    comms_jobs.may_publish(actor, body.school_id, body.audience, list(body.section_ids))


async def _check_places(
    db: TenantDB, school_id: uuid.UUID, class_ids: list[Any], section_ids: list[Any]
) -> None:
    for cid in class_ids:
        cls = await db.get(SchoolClass, uuid.UUID(str(cid)))
        if cls is None or cls.school_id != school_id:
            raise NotFound(code="record.not_found")
    for sid in section_ids:
        sec = await db.get(Section, uuid.UUID(str(sid)))
        if sec is None or sec.school_id != school_id:
            raise NotFound(code="record.not_found")


def _check_title(title: dict[str, str]) -> None:
    if "en" not in title or not title["en"].strip():
        raise ValidationFailed("Give an English title", code="comms.notice_title")


@router.post("/notices", status_code=201, dependencies=[require(N_P)])
async def add_notice(body: NoticeIn, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    not_during_support(actor)
    await _can_publish(db, actor, body)
    _check_title(body.title)
    notices.check_audience(body.audience, body.class_ids, body.section_ids)
    await _check_places(db, body.school_id, body.class_ids, body.section_ids)
    row = Notice(
        id=uuid7(),
        org_id=actor.org_id,
        school_id=body.school_id,
        title=body.title,
        body=body.body,
        audience=body.audience,
        class_ids=[str(x) for x in body.class_ids],
        section_ids=[str(x) for x in body.section_ids],
        needs_ack=body.needs_ack,
        channels=list(dict.fromkeys(body.channels)),
        created_by=actor.account_id,
    )
    db.add(row)
    await db.flush()
    await audit(
        db,
        "comms.notice.drafted",
        target_type="notice",
        target_id=row.id,
        school_id=row.school_id,
        changes={
            "title": body.title,
            "audience": body.audience,
            "class_ids": row.class_ids,
            "section_ids": row.section_ids,
            "needs_ack": body.needs_ack,
            "channels": row.channels,
        },
    )
    return notices.notice_out(row)


@router.patch("/notices/{notice_id}", dependencies=[require(N_P)])
async def edit_notice(
    notice_id: uuid.UUID, body: NoticeEditIn, actor: CurrentActor, db: TenantDB
) -> dict[str, Any]:
    """Changes a draft, or a notice that was published to nobody (it goes back to draft, to
    be published again once its audience is right)."""
    not_during_support(actor)
    row = await db.get(Notice, notice_id)
    if row is None or row.audience == "results":
        raise NotFound(code="record.not_found")
    await _can_publish(db, actor, row)
    if row.status == "published" and await notices.reached_anyone(db, row):
        raise Conflict(
            "This notice has reached families; write a new one instead",
            code="comms.notice_published",
        )
    before = notices.notice_out(row)
    changes = body.model_dump(exclude_none=True)
    if body.title is not None:
        _check_title(body.title)
        row.title = body.title
    if body.body is not None:
        row.body = body.body
    if body.audience is not None:
        row.audience = body.audience
    if body.class_ids is not None:
        row.class_ids = [str(x) for x in body.class_ids]
    if body.section_ids is not None:
        row.section_ids = [str(x) for x in body.section_ids]
    if body.needs_ack is not None:
        row.needs_ack = body.needs_ack
    if body.channels is not None:
        row.channels = list(dict.fromkeys(body.channels))
    notices.check_audience(row.audience, row.class_ids, row.section_ids)
    await _check_places(db, row.school_id, row.class_ids, row.section_ids)
    await _can_publish(db, actor, row)
    row.status, row.published_at, row.published_by = "draft", None, None
    row.updated_by = actor.account_id
    await audit(
        db,
        "comms.notice.changed",
        target_type="notice",
        target_id=row.id,
        school_id=row.school_id,
        changes={
            "was": {k: before[k] for k in ("audience", "class_ids", "section_ids", "status")},
            "set": {
                k: (v if not isinstance(v, list) else [str(x) for x in v])
                for k, v in changes.items()
            },
        },
    )
    return notices.notice_out(row)


@router.post("/notices/{notice_id}/publish", dependencies=[require(N_P)])
async def publish(
    notice_id: uuid.UUID,
    request: Request,
    actor: CurrentActor,
    db: TenantDB,
    response: Response,
    background: bool = False,
) -> dict[str, Any]:
    """With background=true a job reaches everyone (202) and answers as this route does."""
    not_during_support(actor)
    row = await db.get(Notice, notice_id)
    if row is None or row.audience == "results":
        raise NotFound(code="record.not_found")
    await _can_publish(db, actor, row)
    cfg = await comms_settings(request, db, actor, row.school_id)
    if background:
        params = {"notice_id": str(row.id), "settings": cfg.model_dump(mode="json")}
        return await job_actor.start(db, actor, response, comms_jobs.PUBLISH, params, row.school_id)
    return await comms_jobs.publish_notice(db, row, actor.account_id, cfg)


@router.get("/notices", dependencies=[require(N_R)])
async def list_notices(
    school_id: uuid.UUID, actor: CurrentActor, db: TenantDB
) -> dict[str, object]:
    _school(actor, N_R, school_id)
    rows = await db.execute(
        select(Notice)
        .where(Notice.school_id == school_id)
        .order_by(Notice.created_at.desc())
        .limit(200)
    )
    return {"items": [notices.notice_out(n) for n in rows.scalars()]}


@router.get("/notices/{notice_id}/receipts", dependencies=[require(N_R)])
async def receipts(notice_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    row = await db.get(Notice, notice_id)
    if row is None:
        raise NotFound(code="record.not_found")
    scope = actor.scope_for(N_R)
    if not scope.covers_school(row.school_id) and not (
        row.audience == "sections" and {uuid.UUID(s) for s in row.section_ids} <= scope.sections
    ):
        raise NotFound(code="record.not_found")
    return await notices.receipts(db, row)


__all__ = ["UTC", "router"]
