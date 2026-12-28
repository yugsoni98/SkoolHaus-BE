"""Every few minutes: send what waited out the quiet hours, and fall back to the next
channel for WhatsApp messages not delivered in time."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.tenant import TenantContext, tenant_scope
from app.modules.comms import sender
from app.modules.comms.models import Message
from app.modules.comms.settings import CommsSettings
from app.modules.platform import settings_store


async def run_school_jobs(db: AsyncSession, registry: Any, org_id: Any) -> dict[str, int]:
    now = datetime.now(UTC)
    cache: dict[Any, CommsSettings] = {}

    async def cfg(school_id: Any) -> CommsSettings:
        if school_id not in cache:
            cache[school_id] = await settings_store.read(db, registry, org_id, school_id, "comms")
        return cache[school_id]

    released = 0
    for m in (
        await db.execute(
            select(Message)
            .where(Message.status == "held", Message.hold_until <= now)
            .with_for_update(skip_locked=True)
        )
    ).scalars():
        m.status = "queued"
        await sender.deliver(db, m, await cfg(m.school_id))
        released += 1
    fell = 0
    for m in (
        await db.execute(
            select(Message)
            .where(
                Message.status == "sent",
                Message.channel == "whatsapp",
                Message.delivered_at.is_(None),
            )
            .with_for_update(skip_locked=True)
        )
    ).scalars():
        s = await cfg(m.school_id)
        due = m.sent_at is not None and m.sent_at < now - timedelta(minutes=s.fallback_minutes)
        if due and await sender.fallback(db, m, s):
            fell += 1
    return {"released": released, "fallbacks": fell}


async def every_few_minutes(sessions: async_sessionmaker[AsyncSession], registry: Any) -> int:
    total = 0
    async with sessions() as db, db.begin():
        orgs = (await db.execute(text("SELECT org_id FROM tenant_route"))).scalars().all()
        for org_id in orgs:
            await db.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_id)})
            with tenant_scope(TenantContext(org_id=org_id)):
                r = await run_school_jobs(db, registry, org_id)
            total += r["released"] + r["fallbacks"]
        await db.execute(text("SELECT set_config('app.org_id', '', true)"))
    return total
