"""Online payments: the school's gateway account, orders for checkout, signed webhooks
taken once each, and refunds. The payment row is made only from a verified webhook, never
from what the browser says after checkout."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.config import get_settings
from app.core.crypto import decrypt_field, encrypt_field
from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, NotAuthenticated, ValidationFailed
from app.modules.audit.writer import audit
from app.modules.fees import gateway, ledger
from app.modules.fees.gateway import Credentials, GatewayError
from app.modules.fees.invoices import status_of
from app.modules.fees.ledger import Leg
from app.modules.fees.models import (
    FeeRefund,
    GatewayAccount,
    GatewayOrder,
    Invoice,
    Payment,
    PaymentAllocation,
    ReconIssue,
    WebhookInbox,
)
from app.modules.fees.payments import ACCOUNT, collect, family
from app.modules.fees.settings import FeesSettings
from app.modules.people.models import Student

PURPOSE = "gateway"
ORDER_MINUTES = 30


def _creds(acc: GatewayAccount) -> Credentials:
    return Credentials(
        acc.key_id,
        decrypt_field(acc.key_secret, PURPOSE),
        decrypt_field(acc.webhook_secret, PURPOSE),
    )


async def set_account(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    provider: str,
    key_id: str,
    key_secret: str,
    webhook_secret: str,
    actor_id: uuid.UUID | None,
) -> GatewayAccount:
    if provider not in gateway.ADAPTERS:
        raise ValidationFailed("Unknown payment provider", code="fees.provider")
    if provider == "fake" and get_settings().is_deployed:
        raise ValidationFailed(
            "The test payment provider can't be used on a live system", code="fees.provider"
        )
    row = (
        await db.execute(
            select(GatewayAccount).where(
                GatewayAccount.school_id == school_id, GatewayAccount.provider == provider
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = GatewayAccount(
            id=uuid7(), org_id=org_id, school_id=school_id, provider=provider, created_by=actor_id
        )
        db.add(row)
    row.key_id = key_id
    row.key_secret = encrypt_field(key_secret, PURPOSE)
    row.webhook_secret = encrypt_field(webhook_secret, PURPOSE)
    row.active = True
    row.updated_by = actor_id
    await db.flush()
    await audit(
        db,
        "fees.gateway.saved",
        target_type="school",
        target_id=school_id,
        changes={"provider": provider, "key_id": key_id},
    )
    return row


def account_out(acc: GatewayAccount) -> dict[str, Any]:
    return {
        "school_id": str(acc.school_id),
        "provider": acc.provider,
        "key_id": acc.key_id,
        "active": acc.active,
        "secrets": "saved",
    }


async def _account(db: AsyncSession, school_id: uuid.UUID, provider: str) -> GatewayAccount:
    acc = (
        await db.execute(
            select(GatewayAccount).where(
                GatewayAccount.school_id == school_id,
                GatewayAccount.provider == provider,
                GatewayAccount.active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if acc is None:
        raise Conflict("Online payment is not set up for this school", code="fees.online_off")
    return acc


async def open_due(db: AsyncSession, students: list[uuid.UUID], school_id: uuid.UUID) -> int:
    rows = (
        (
            await db.execute(
                select(Invoice).where(
                    Invoice.student_id.in_(students),
                    Invoice.school_id == school_id,
                    Invoice.status.in_(("open", "part_paid")),
                )
            )
        )
        .scalars()
        .all()
    )
    return sum(i.due for i in rows)


async def start_order(
    db: AsyncSession,
    student: Student,
    amount: int | None,
    whole_family: bool,
    settings: FeesSettings,
    actor_id: uuid.UUID | None,
) -> dict[str, Any]:
    if settings.online_provider == "off":
        raise Conflict("Online payment is switched off for this school", code="fees.online_off")
    acc = await _account(db, student.school_id, settings.online_provider)
    students = await family(db, student) if whole_family else [student.id]
    due = await open_due(db, students, student.school_id)
    amount = amount or due
    if amount <= 0:
        raise ValidationFailed("Nothing is due right now", code="fees.nothing_due")
    if amount > due:
        raise ValidationFailed(
            "Online payment can be up to the amount due", code="fees.more_than_due"
        )
    oid = uuid7()
    gw = gateway.adapter(acc.provider, _creds(acc))
    try:
        provider_order = await gw.create_order(
            amount,
            str(oid),
            {"org_id": str(student.org_id), "school_id": str(student.school_id), "order": str(oid)},
        )
    except GatewayError as e:
        raise Conflict(
            "The payment gateway did not answer. Try again.", code="fees.gateway_unavailable"
        ) from e
    order = GatewayOrder(
        id=oid,
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        provider=acc.provider,
        provider_order_id=provider_order,
        amount=amount,
        whole_family=whole_family,
        expires_at=datetime.now(UTC) + timedelta(minutes=ORDER_MINUTES),
        created_by=actor_id,
    )
    db.add(order)
    await db.flush()
    return {
        "order_id": str(order.id),
        "provider": acc.provider,
        "provider_order_id": provider_order,
        "key_id": acc.key_id,
        "amount": amount,
        "currency": "INR",
        "expires_at": order.expires_at.isoformat(),
    }


# Webhooks -------------------------------------------------------------------------------


async def _signer(
    db: AsyncSession, provider: str, raw: bytes, signature: str | None
) -> GatewayAccount:
    accounts = (
        (
            await db.execute(
                select(GatewayAccount).where(
                    GatewayAccount.provider == provider, GatewayAccount.active.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    for acc in accounts:
        if gateway.signature_ok(_creds(acc).webhook_secret, raw, signature):
            return acc
    raise NotAuthenticated("Bad signature", code="fees.webhook_signature")


async def _issue(
    db: AsyncSession,
    acc: GatewayAccount,
    kind: str,
    detail: dict[str, Any],
    order: GatewayOrder | None = None,
    payment: Payment | None = None,
) -> None:
    await db.execute(
        insert(ReconIssue)
        .values(
            id=uuid7(),
            org_id=acc.org_id,
            school_id=order.school_id if order else acc.school_id,
            kind=kind,
            ref=str(detail.get("payment") or detail.get("refund") or "")[:80],
            on_date=school_today(),
            gateway_order_id=order.id if order else None,
            payment_id=payment.id if payment else None,
            detail=detail,
        )
        .on_conflict_do_nothing()
    )


async def take_payment(
    db: AsyncSession,
    acc: GatewayAccount,
    entity: dict[str, Any],
    settings_for: Any,
) -> str:
    """One captured gateway payment becomes one receipt. Safe to call twice."""
    pid = str(entity.get("id", ""))
    existing = (
        await db.execute(select(Payment).where(Payment.provider_payment_id == pid))
    ).scalar_one_or_none()
    if existing is not None:
        return "already_recorded"
    order = (
        await db.execute(
            select(GatewayOrder)
            .where(GatewayOrder.provider_order_id == str(entity.get("order_id", "")))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if order is None or order.school_id != acc.school_id:
        await _issue(db, acc, "unknown_order", {"payment": pid, "amount": entity.get("amount")})
        return "unknown_order"
    student = await db.get(Student, order.student_id)
    assert student is not None
    amount = int(entity.get("amount", 0))
    if entity.get("currency", "INR") != "INR" or amount <= 0:
        await _issue(db, acc, "bad_payment", {"payment": pid}, order)
        return "bad_payment"
    settings: FeesSettings = await settings_for(student.school_id)
    pay = await collect(
        db,
        student,
        amount,
        "online",
        pid,
        None,
        datetime.fromtimestamp(
            int(entity.get("created_at", 0)) or datetime.now(UTC).timestamp(), UTC
        ).date(),
        order.whole_family,
        settings,
        None,
        provider_payment_id=pid,
        gateway_order_id=order.id,
    )
    if order.status == "paid":  # a second payment against one order
        await _issue(db, acc, "paid_twice", {"payment": pid}, order, pay)
    elif amount != order.amount:
        await _issue(
            db, acc, "amount_mismatch", {"expected": order.amount, "got": amount}, order, pay
        )
    order.status = "paid"
    order.payment_id = order.payment_id or pay.id
    await db.flush()
    return "recorded"


async def receive(
    db: AsyncSession,
    provider: str,
    raw: bytes,
    signature: str | None,
    event_id: str | None,
    settings_for: Any,
) -> dict[str, str]:
    acc = await _signer(db, provider, raw, signature)
    try:
        body = json.loads(raw)
    except ValueError:
        raise ValidationFailed("Body is not JSON", code="fees.webhook_body") from None
    event = str(body.get("event", ""))[:60]
    key = (event_id or "")[:80] or gateway.sign("id", raw)[:40]
    inserted = (
        await db.execute(
            insert(WebhookInbox)
            .values(
                id=uuid7(),
                org_id=acc.org_id,
                provider=provider,
                event_id=key,
                event=event,
                payload=body,
            )
            .on_conflict_do_nothing()
            .returning(WebhookInbox.id)
        )
    ).scalar_one_or_none()
    if inserted is None:
        return {"status": "duplicate"}
    row = await db.get(WebhookInbox, inserted)
    assert row is not None
    payload = body.get("payload", {})
    if event in ("payment.captured", "order.paid"):
        result = await take_payment(
            db, acc, payload.get("payment", {}).get("entity", {}), settings_for
        )
    elif event in ("refund.processed", "refund.failed"):
        entity = payload.get("refund", {}).get("entity", {})
        ref = (
            await db.execute(
                select(FeeRefund).where(FeeRefund.provider_refund_id == str(entity.get("id")))
            )
        ).scalar_one_or_none()
        if ref is not None:
            ref.status = "done" if event == "refund.processed" else "failed"
            if ref.status == "failed":
                await _issue(db, acc, "refund_failed", {"refund": ref.provider_refund_id})
        result = "refund_updated" if ref else "unknown_refund"
    else:
        result = "ignored"
    row.status = result
    row.processed_at = datetime.now(UTC)
    await db.flush()
    return {"status": result}


# Refunds --------------------------------------------------------------------------------


async def refund(
    db: AsyncSession,
    pay: Payment,
    amount: int,
    reason: str,
    actor_id: uuid.UUID | None,
) -> FeeRefund:
    """Gives money back. It comes out of any credit first, then reopens the newest dues
    this payment settled, and the ledger records it on the day."""
    if pay.status != "cleared":
        raise Conflict("Only a cleared payment can be refunded", code="fees.not_refundable")
    if amount <= 0 or amount > pay.amount - pay.refunded:
        raise ValidationFailed(
            "The refund is more than what is left of the payment", code="fees.refund_amount"
        )
    provider_refund: str | None = None
    if pay.method == "online":
        order = await db.get(GatewayOrder, pay.gateway_order_id) if pay.gateway_order_id else None
        if order is None or not pay.provider_payment_id:
            raise Conflict("The gateway payment can't be found", code="fees.no_gateway_payment")
        acc = await _account(db, pay.school_id, order.provider)
        try:
            provider_refund = await gateway.adapter(acc.provider, _creds(acc)).refund(
                pay.provider_payment_id, amount, {"receipt": pay.receipt_number}
            )
        except GatewayError as e:
            raise Conflict(
                "The gateway did not accept the refund", code="fees.gateway_refused"
            ) from e
    left = amount
    back: dict[uuid.UUID, int] = {}
    from_credit = min(left, pay.unallocated)
    if from_credit:
        pay.unallocated -= from_credit
        back[pay.student_id] = from_credit
        left -= from_credit
    if left:
        allocs = (
            (
                await db.execute(
                    select(PaymentAllocation)
                    .where(PaymentAllocation.payment_id == pay.id)
                    .order_by(PaymentAllocation.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        for a in allocs:
            if left == 0:
                break
            take = min(left, a.amount)
            inv = await db.get(Invoice, a.invoice_id, with_for_update=True)
            assert inv is not None
            inv.paid -= take
            inv.status = status_of(inv)
            a.amount -= take
            if a.amount == 0:
                await db.delete(a)
            back[a.student_id] = back.get(a.student_id, 0) + take
            left -= take
    pay.refunded += amount
    if pay.refunded == pay.amount:
        pay.status = "refunded"
    row = FeeRefund(
        id=uuid7(),
        org_id=pay.org_id,
        school_id=pay.school_id,
        payment_id=pay.id,
        amount=amount,
        reason=reason,
        method=pay.method,
        status="pending" if provider_refund else "done",
        provider_refund_id=provider_refund,
        created_by=actor_id,
    )
    db.add(row)
    await ledger.post(
        db,
        pay.org_id,
        pay.school_id,
        school_today(),
        f"Refund on {pay.receipt_number}",
        "refund",
        row.id,
        [Leg(ledger.RECEIVABLE, debit=v, student_id=k) for k, v in back.items()]
        + [Leg(ACCOUNT[pay.method], credit=amount)],
        actor_id,
    )
    await db.flush()
    await audit(
        db,
        "fees.payment.refunded",
        target_type="student",
        target_id=pay.student_id,
        changes={"receipt": pay.receipt_number, "amount": amount, "reason": reason},
    )
    return row


def refund_out(r: FeeRefund) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "payment_id": str(r.payment_id),
        "amount": r.amount,
        "reason": r.reason,
        "method": r.method,
        "status": r.status,
    }


# Test mode ------------------------------------------------------------------------------


async def pay_in_test(db: AsyncSession, order: GatewayOrder, settings_for: Any) -> dict[str, str]:
    """Plays the parent finishing checkout with the fake provider: the fake gateway sends its
    signed webhook, and the usual webhook path records the receipt."""
    if order.provider != "fake" or get_settings().is_deployed:
        raise Conflict("Only test payments can be finished here", code="fees.not_test_mode")
    if order.status != "created" or order.expires_at < datetime.now(UTC):
        raise Conflict("This payment has already ended", code="fees.order_ended")
    acc = await _account(db, order.school_id, "fake")
    fake = gateway.Fake(_creds(acc))
    if order.provider_order_id not in gateway.FAKE.orders:  # the server restarted
        gateway.FAKE.orders[order.provider_order_id] = {
            "id": order.provider_order_id,
            "amount": order.amount,
            "notes": {},
        }
    body, headers = fake.capture(order.provider_order_id, int(datetime.now(UTC).timestamp()))
    return await receive(
        db,
        "fake",
        body,
        headers["X-Razorpay-Signature"],
        headers["X-Razorpay-Event-Id"],
        settings_for,
    )
