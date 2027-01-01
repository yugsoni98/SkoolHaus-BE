"""Choosing a channel per person, sending, and falling back.

For each person the channels are tried in the school's order (app push, WhatsApp, SMS,
email by default). A channel is usable when the person can be reached on it, the school
has a provider for it, a template exists in a language the person reads, and, for
WhatsApp, the parent has opted in. During quiet hours a message waits until morning. At
the month's cost cap, paid channels are skipped."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_field, encrypt_field
from app.core.db.ids import uuid7
from app.modules.comms import adapters, templates
from app.modules.comms.adapters import SendError
from app.modules.comms.models import CommsProvider, Message, PushDevice
from app.modules.comms.settings import CommsSettings
from app.modules.identity.models import Person
from app.modules.people.models import ConsentRecord, Guardian, Student, StudentGuardian

IST = ZoneInfo("Asia/Kolkata")
PURPOSE = "comms"
# Messages sent to many families at once; by SMS or WhatsApp they go only in test mode
# until comms_broadcast_live is switched on.
BROADCASTS = ("notice", "results_published")
NOT_LIVE = "notices go by SMS or WhatsApp in test mode only"


def broadcast_held(key: str, channel: str, provider: str) -> bool:
    from app.core.config import get_settings

    return (
        key in BROADCASTS
        and channel in ("sms", "whatsapp")
        and provider not in ("test", "fake")
        and not get_settings().comms_broadcast_live
    )


@dataclass(frozen=True)
class Recipient:
    guardian_id: uuid.UUID | None
    account_id: uuid.UUID | None
    phone: str | None
    email: str | None
    languages: tuple[str, ...]


def secret_of(p: CommsProvider) -> dict[str, Any]:
    if not p.secret:
        return {}
    data: dict[str, Any] = json.loads(decrypt_field(p.secret, PURPOSE))
    return data


def seal(data: dict[str, Any]) -> str:
    return encrypt_field(json.dumps(data), PURPOSE)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def guardians_of(
    db: AsyncSession, student: Student, fees: bool, default_language: str
) -> list[Recipient]:
    stmt = (
        select(Guardian, Person, StudentGuardian)
        .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
        .join(Person, Person.id == Guardian.person_id)
        .where(
            StudentGuardian.student_id == student.id,
            StudentGuardian.gets_messages.is_(True),
            StudentGuardian.restriction.is_(None),
        )
    )
    if fees:
        stmt = stmt.where(StudentGuardian.gets_fee_messages.is_(True))
    out = []
    for g, p, _ in (await db.execute(stmt)).all():
        langs = tuple(
            dict.fromkeys([p.preferred_language or default_language, default_language, "en"])
        )
        out.append(
            Recipient(g.id, g.account_id, str(g.phones[0]) if g.phones else None, g.email, langs)
        )
    return out


async def whatsapp_opted_in(
    db: AsyncSession, student_id: uuid.UUID, guardian_id: uuid.UUID | None
) -> bool:
    row = (
        await db.execute(
            select(ConsentRecord.given)
            .where(
                ConsentRecord.student_id == student_id,
                ConsentRecord.purpose == "whatsapp",
                (ConsentRecord.guardian_id == guardian_id) | ConsentRecord.guardian_id.is_(None),
            )
            .order_by(ConsentRecord.created_at.desc(), ConsentRecord.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return bool(row)


async def providers(db: AsyncSession, school_id: uuid.UUID) -> dict[str, CommsProvider]:
    rows = (
        await db.execute(
            select(CommsProvider).where(
                CommsProvider.school_id == school_id, CommsProvider.active.is_(True)
            )
        )
    ).scalars()
    return {p.channel: p for p in rows}


def quiet_until(now: datetime, settings: CommsSettings) -> datetime | None:
    local = now.astimezone(IST)
    start = time.fromisoformat(settings.quiet_start)
    end = time.fromisoformat(settings.quiet_end)
    t = local.time()
    quiet = (t >= start or t < end) if start > end else (start <= t < end)
    if not quiet:
        return None
    day = local.date() if t < end else local.date() + timedelta(days=1)
    return datetime.combine(day, end, IST).astimezone(UTC)


def price(settings: CommsSettings, channel: str, category: str) -> int:
    if channel == "whatsapp":
        return int(settings.prices.get(f"whatsapp_{category}", 0))
    return int(settings.prices.get(channel, 0))


async def month_spend(db: AsyncSession, school_id: uuid.UUID, now: datetime) -> int:
    start = now.astimezone(IST).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = (
        await db.execute(
            select(func.coalesce(func.sum(Message.cost), 0)).where(
                Message.school_id == school_id, Message.sent_at >= start
            )
        )
    ).scalar_one()
    return int(total)


async def _usable(
    db: AsyncSession,
    channel: str,
    r: Recipient,
    student_id: uuid.UUID | None,
    have: dict[str, CommsProvider],
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    key: str,
) -> tuple[templates.Resolved, str] | None:
    if channel not in have or broadcast_held(key, channel, have[channel].provider):
        return None
    address: str | None = None
    if channel == "push":
        if r.account_id is None:
            return None
        dev = (
            (
                await db.execute(
                    select(PushDevice)
                    .where(PushDevice.account_id == r.account_id)
                    .order_by(PushDevice.last_seen.desc())
                )
            )
            .scalars()
            .first()
        )
        address = decrypt_field(dev.token, PURPOSE) if dev else None
    elif channel in ("whatsapp", "sms"):
        address = r.phone
        if channel == "whatsapp" and (
            student_id is None or not await whatsapp_opted_in(db, student_id, r.guardian_id)
        ):
            return None
    elif channel == "email":
        address = r.email
    if not address:
        return None
    tpl = await templates.resolve(db, org_id, school_id, key, channel, list(r.languages))
    if tpl is None or (channel == "sms" and not tpl.dlt_template_id):
        return None
    return tpl, address


async def queue(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    key: str,
    student_id: uuid.UUID | None,
    people: list[Recipient],
    values: dict[str, Any],
    settings: CommsSettings,
    dedupe: str | None,
    skip: tuple[str, ...] = (),
    fallback_of: uuid.UUID | None = None,
) -> list[Message]:
    have = await providers(db, school_id)
    now = datetime.now(UTC)
    hold = quiet_until(now, settings)
    made: list[Message] = []
    for r in people:
        chosen = None
        for ch in settings.channel_order:
            if ch in skip:
                continue
            got = await _usable(db, ch, r, student_id, have, org_id, school_id, key)
            if got:
                chosen = (ch, *got)
                break
        mid = uuid7()
        tag = f"{dedupe}:{r.guardian_id or r.account_id}" if dedupe else None
        if chosen is None:
            row = {
                "id": mid,
                "org_id": org_id,
                "school_id": school_id,
                "key": key,
                "student_id": student_id,
                "guardian_id": r.guardian_id,
                "account_id": r.account_id,
                "channel": "none",
                "language": r.languages[0],
                "body": "",
                "variables": values,
                "status": "skipped",
                "reason": "no channel reaches this person",
                "dedupe": tag,
                "fallback_of": fallback_of,
            }
        else:
            ch, tpl, address = chosen
            row = {
                "id": mid,
                "org_id": org_id,
                "school_id": school_id,
                "key": key,
                "student_id": student_id,
                "guardian_id": r.guardian_id,
                "account_id": r.account_id,
                "channel": ch,
                "provider": have[ch].provider,
                "address": encrypt_field(address, PURPOSE),
                "language": tpl.language,
                "body": templates.render(tpl.body, values, ch),
                "variables": templates.sms_values(values) if ch == "sms" else values,
                "status": "held" if hold else "queued",
                "hold_until": hold,
                "dedupe": tag,
                "fallback_of": fallback_of,
            }
        got_id = (
            await db.execute(
                insert(Message).values(row).on_conflict_do_nothing().returning(Message.id)
            )
        ).scalar_one_or_none()
        if got_id is None:
            continue  # already sent for this event
        msg = await db.get(Message, got_id)
        assert msg is not None
        made.append(msg)
    for m in made:
        if m.status == "queued":
            await deliver(db, m, settings)
    return made


async def deliver(db: AsyncSession, m: Message, settings: CommsSettings) -> None:
    have = await providers(db, m.school_id)
    p = have.get(m.channel)
    if p is None:
        m.status, m.reason = "failed", "provider switched off"
        return
    if broadcast_held(m.key, m.channel, p.provider):
        m.status, m.reason = "skipped", NOT_LIVE
        return
    tpl = await templates.resolve(db, m.org_id, m.school_id, m.key, m.channel, [m.language])
    if tpl is None:
        m.status, m.reason = "failed", "template no longer available"
        return
    now = datetime.now(UTC)
    cost = price(settings, m.channel, tpl.category)
    if (
        cost
        and settings.monthly_cap is not None
        and (await month_spend(db, m.school_id, now) + cost > settings.monthly_cap)
    ):
        m.status, m.reason = "skipped", "monthly cost cap reached"
        await fallback(db, m, settings)
        return
    try:
        sender = adapters.adapter(m.channel, p.provider, p.config, secret_of(p))
        m.provider_id = await sender.send(
            decrypt_field(m.address or "", PURPOSE), m.body, tpl, m.variables
        )
    except SendError as e:
        m.status, m.reason = "failed", str(e)[:120]
        await db.flush()
        await fallback(db, m, settings)
        return
    if p.provider == "test":
        # Nothing left SkoolHaus: count it as delivered so no fallback follows, at no cost.
        m.status, m.sent_at, m.delivered_at, m.cost = "delivered", now, now, 0
        m.reason = "test mode: logged, not sent"
        await db.flush()
        return
    m.status, m.sent_at, m.cost = "sent", now, cost
    await db.flush()


async def fallback(db: AsyncSession, m: Message, settings: CommsSettings) -> Message | None:
    """Try the next channels for the same person, once."""
    if m.channel in ("email", "none"):
        return None
    already = (await db.execute(select(Message.id).where(Message.fallback_of == m.id))).first()
    if already:
        return None
    order = settings.channel_order
    tried = tuple(order[: order.index(m.channel) + 1]) if m.channel in order else (m.channel,)
    langs = tuple(dict.fromkeys([m.language, settings.default_language, "en"]))
    phone = email = None
    if m.guardian_id:
        g = await db.get(Guardian, m.guardian_id)
        if g:
            phone, email = (str(g.phones[0]) if g.phones else None), g.email
    r = Recipient(m.guardian_id, m.account_id, phone, email, langs)
    made = await queue(
        db,
        m.org_id,
        m.school_id,
        m.key,
        m.student_id,
        [r],
        m.variables,
        settings,
        f"fallback:{m.id}",
        skip=tried,
        fallback_of=m.id,
    )
    return made[0] if made else None


def message_out(m: Message) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "key": m.key,
        "student_id": str(m.student_id) if m.student_id else None,
        "guardian_id": str(m.guardian_id) if m.guardian_id else None,
        "channel": m.channel,
        "provider": m.provider,
        "test": m.provider == "test",
        "parts": adapters.sms_parts(m.body) if m.channel == "sms" else None,
        "language": m.language,
        "body": m.body,
        "status": m.status,
        "reason": m.reason,
        "cost": m.cost,
        "fallback_of": str(m.fallback_of) if m.fallback_of else None,
        "sent_at": m.sent_at.isoformat() if m.sent_at else None,
        "delivered_at": m.delivered_at.isoformat() if m.delivered_at else None,
        "read_at": m.read_at.isoformat() if m.read_at else None,
        "created_at": m.created_at.isoformat() if m.created_at else None,
    }
