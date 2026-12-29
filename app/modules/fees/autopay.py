"""UPI AutoPay: a parent approves a monthly mandate with a cap, and on the charge day the
school takes what is due, never more than the cap.

The e-mandate rules ask that the payer is told of each charge at least a day ahead, so the
daily run works in two steps: it records tomorrow's notices (the amount is fixed then) and
charges today's, never more than the notice said. Charges go through the same receipt path
as a webhook, so a charge can't be recorded twice.

Only the fake provider can approve and charge here. A real one needs the school's own
gateway account with recurring payments switched on.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, ValidationFailed
from app.modules.audit.writer import audit
from app.modules.fees import gateway, online
from app.modules.fees.gateway import GatewayError
from app.modules.fees.models import FeeMandate, GatewayOrder
from app.modules.fees.payments import family
from app.modules.fees.settings import FeesSettings
from app.modules.people.models import Student


def test_mode(provider: str) -> bool:
    """The fake provider plays the parent's UPI app. Never outside local and test."""
    return provider == "fake" and not get_settings().is_deployed


def mandate_out(m: FeeMandate) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "student_id": str(m.student_id),
        "provider": m.provider,
        "max_amount": m.max_amount,
        "charge_day": m.charge_day,
        "whole_family": m.whole_family,
        "status": m.status,
        "test_mode": test_mode(m.provider),
        "next_notice": (
            {"on": m.notice_for.isoformat(), "amount": m.notice_amount}
            if m.notice_for and m.notice_for != m.last_charged_on
            else None
        ),
        "last_charged_on": m.last_charged_on.isoformat() if m.last_charged_on else None,
        "last_result": m.last_result,
    }


async def setup(
    db: AsyncSession,
    student: Student,
    account_id: uuid.UUID,
    max_amount: int,
    charge_day: int,
    whole_family: bool,
    settings: FeesSettings,
) -> FeeMandate:
    if settings.online_provider == "off":
        raise Conflict("Online payment is switched off for this school", code="fees.online_off")
    if max_amount > settings.autopay_max:
        raise ValidationFailed(
            "AutoPay can take at most Rs 15,000 in one charge",
            code="fees.autopay_cap",
            details={"max": settings.autopay_max},
        )
    live = (
        await db.execute(
            select(FeeMandate).where(
                FeeMandate.student_id == student.id, FeeMandate.status.in_(("pending", "active"))
            )
        )
    ).scalar_one_or_none()
    if live is not None:
        raise Conflict("AutoPay is already set up for this child", code="fees.mandate_exists")
    acc = await online._account(db, student.school_id, settings.online_provider)
    mid = uuid7()
    try:
        provider_id = await gateway.adapter(acc.provider, online._creds(acc)).create_mandate(
            max_amount, {"school_id": str(student.school_id), "mandate": str(mid)}
        )
    except GatewayError as e:
        raise Conflict(
            "AutoPay isn't available on this school's payment account yet",
            code="fees.autopay_unavailable",
        ) from e
    m = FeeMandate(
        id=mid,
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        account_id=account_id,
        provider=acc.provider,
        provider_mandate_id=provider_id,
        max_amount=max_amount,
        charge_day=charge_day,
        whole_family=whole_family,
        status="pending",
        created_by=account_id,
    )
    db.add(m)
    await db.flush()
    await audit(
        db,
        "fees.autopay.requested",
        target_type="student",
        target_id=student.id,
        changes={"max_amount": max_amount, "charge_day": charge_day},
    )
    return m


async def approve_in_test(db: AsyncSession, m: FeeMandate) -> FeeMandate:
    """Plays the parent approving the mandate in their UPI app."""
    if not test_mode(m.provider):
        raise Conflict("The parent approves AutoPay in their UPI app", code="fees.autopay_live")
    if m.status != "pending":
        raise Conflict("This AutoPay isn't waiting for approval", code="fees.mandate_state")
    m.status = "active"
    await db.flush()
    await audit(db, "fees.autopay.approved", target_type="student", target_id=m.student_id)
    return m


async def cancel(db: AsyncSession, m: FeeMandate, actor_id: uuid.UUID | None) -> FeeMandate:
    if m.status == "cancelled":
        return m
    acc = await online._account(db, m.school_id, m.provider)
    try:
        await gateway.adapter(acc.provider, online._creds(acc)).cancel_mandate(
            m.provider_mandate_id
        )
    except GatewayError as e:
        raise Conflict(
            "The gateway did not cancel the AutoPay. Try again.", code="fees.gateway_refused"
        ) from e
    m.status = "cancelled"
    m.updated_by = actor_id
    await db.flush()
    await audit(db, "fees.autopay.cancelled", target_type="student", target_id=m.student_id)
    return m


async def _due_for(db: AsyncSession, m: FeeMandate, student: Student) -> int:
    students = await family(db, student) if m.whole_family else [student.id]
    return await online.open_due(db, students, student.school_id)


async def run(
    db: AsyncSession, school_id: uuid.UUID, on: date, settings_for: Any, dry_run: bool
) -> dict[str, Any]:
    """Tells tomorrow's charges and takes today's. A dry run only counts them."""
    tomorrow = on + timedelta(days=1)
    rows = list(
        (
            await db.execute(
                select(FeeMandate)
                .where(FeeMandate.school_id == school_id, FeeMandate.status == "active")
                .with_for_update()
            )
        ).scalars()
    )
    notices, charges = [], []
    for m in rows:
        student = await db.get(Student, m.student_id)
        assert student is not None
        if m.notice_for == on and m.last_charged_on != on:
            amount = min(await _due_for(db, m, student), m.notice_amount or 0)
            item: dict[str, Any] = {
                "mandate_id": str(m.id),
                "student_id": str(m.student_id),
                "amount": amount,
            }
            if amount <= 0:
                item["result"] = "nothing_due"
            elif dry_run:
                item["result"] = "would_charge"
            else:
                item["result"] = await _charge(db, m, student, amount, settings_for)
            if not dry_run:
                m.last_charged_on = on
                m.last_result = item["result"]
            charges.append(item)
        if m.charge_day == tomorrow.day and m.notice_for != tomorrow:
            amount = min(await _due_for(db, m, student), m.max_amount)
            if amount > 0:
                notices.append(
                    {
                        "mandate_id": str(m.id),
                        "student_id": str(m.student_id),
                        "amount": amount,
                        "on": tomorrow.isoformat(),
                    }
                )
                if not dry_run:
                    m.notice_for, m.notice_amount = tomorrow, amount
    await db.flush()
    return {"on": on.isoformat(), "dry_run": dry_run, "notices": notices, "charges": charges}


async def _charge(
    db: AsyncSession, m: FeeMandate, student: Student, amount: int, settings_for: Any
) -> str:
    settings: FeesSettings = await settings_for(student.school_id)
    try:
        order = await online.start_order(db, student, amount, m.whole_family, settings, None)
    except (Conflict, ValidationFailed) as e:
        return str(getattr(e, "code", "failed"))[:40]
    acc = await online._account(db, m.school_id, m.provider)
    try:
        entity = await gateway.adapter(acc.provider, online._creds(acc)).charge_mandate(
            m.provider_mandate_id,
            order["provider_order_id"],
            amount,
            int(datetime.now(UTC).timestamp()),
        )
    except GatewayError:
        row = await db.get(GatewayOrder, uuid.UUID(order["order_id"]))
        if row is not None:
            row.status = "expired"
        return "failed"
    return await online.take_payment(db, acc, entity, settings_for)
