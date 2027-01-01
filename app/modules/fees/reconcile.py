"""Nightly reconciliation: the gateway's list of payments for a day against our receipts.

- captured at the gateway, known order, no receipt here: the webhook was missed, so the
  receipt is made now and an issue records it
- captured at the gateway, order unknown: an issue for the accountant
- a receipt here that the gateway doesn't list: an issue
- orders never paid within their time are marked expired

Both sides go by the school's own day (India): the gateway's list is asked for midnight to
midnight IST, and an online receipt is dated in IST too.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.fees import gateway, online
from app.modules.fees.gateway import GatewayError
from app.modules.fees.models import GatewayAccount, GatewayOrder, Payment

IST = ZoneInfo("Asia/Kolkata")


def day_bounds(on: date) -> tuple[int, int]:
    start = datetime.combine(on, time(0), IST)
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


async def reconcile_school(
    db: AsyncSession, school_id: uuid.UUID, on: date, settings_for: Any
) -> dict[str, Any]:
    accounts = (
        (
            await db.execute(
                select(GatewayAccount).where(
                    GatewayAccount.school_id == school_id, GatewayAccount.active.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    out: dict[str, Any] = {
        "on": on.isoformat(),
        "checked": 0,
        "recovered": 0,
        "issues": 0,
        "expired": 0,
        "errors": [],
    }
    start, end = day_bounds(on)
    for acc in accounts:
        gw = gateway.adapter(acc.provider, online._creds(acc))
        try:
            theirs = [
                p
                for p in await gw.payments_between(start, end)
                if p.get("status") in ("captured", "refunded")
            ]
        except GatewayError as e:
            out["errors"].append(f"{acc.provider}: {e}"[:200])
            continue
        out["checked"] += len(theirs)
        ids = {str(p["id"]) for p in theirs}
        ours = {
            p.provider_payment_id: p
            for p in (
                await db.execute(
                    select(Payment).where(
                        Payment.school_id == school_id,
                        Payment.method == "online",
                        Payment.received_on == on,
                    )
                )
            ).scalars()
        }
        for p in theirs:
            if str(p["id"]) in ours:
                continue
            result = await online.take_payment(db, acc, p, settings_for)
            if result == "already_recorded":  # a receipt here already, on another day
                continue
            if result == "recorded":
                out["recovered"] += 1
                pay = (
                    await db.execute(
                        select(Payment).where(Payment.provider_payment_id == str(p["id"]))
                    )
                ).scalar_one()
                await online._issue(
                    db, acc, "missed_webhook", {"payment": str(p["id"])}, payment=pay
                )
            out["issues"] += 1
        for pid, pay in ours.items():
            if pid and pid not in ids and pay.status != "bounced":
                await online._issue(db, acc, "not_at_gateway", {"payment": pid}, payment=pay)
                out["issues"] += 1
    res = await db.execute(
        update(GatewayOrder)
        .where(
            GatewayOrder.school_id == school_id,
            GatewayOrder.status == "created",
            GatewayOrder.expires_at < datetime.now(UTC) - timedelta(hours=6),
        )
        .values(status="expired")
    )
    out["expired"] = res.rowcount or 0  # type: ignore[attr-defined]
    await db.flush()
    return out


async def nightly(sessions: async_sessionmaker[AsyncSession], registry: Any) -> int:
    """Every school with a gateway account, for yesterday in India, each in its own
    transaction. Returns how many schools were checked."""
    from app.modules.fees.jobs import run_each_school

    out = await run_each_school(sessions, "reconcile", registry)
    return int(out["schools"])


async def late_fees_nightly(sessions: async_sessionmaker[AsyncSession]) -> int:
    """Late fees for every school, once a day, each in its own transaction; running it twice
    changes nothing. Returns how many invoices changed."""
    from app.modules.fees.jobs import run_each_school

    out = await run_each_school(sessions, "late_fees")
    return int(out["total"])
