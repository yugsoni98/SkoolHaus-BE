"""Automatic messages: an absence alert when a pupil is marked absent (withdrawn if the
mark is corrected before it goes), a receipt when a payment is taken, and fee reminders
a few days before and after a due date. Each goes once per event and person."""

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.tenant import TenantContext, maybe_tenant, tenant_scope
from app.core.events.handlers import on
from app.core.modules.guard import module_on
from app.core.pdf import rupees
from app.modules.comms import sender
from app.modules.comms.models import Message
from app.modules.comms.settings import CommsSettings
from app.modules.identity.models import Person
from app.modules.people.models import Student
from app.modules.platform.models import School


def _registry() -> Any:
    from app.core.config import get_settings
    from app.core.modules.registry import ModuleRegistry, discover

    return ModuleRegistry(discover(get_settings().enabled_modules))


async def _cfg(db: AsyncSession, student: Student, registry: Any = None) -> CommsSettings:
    from app.modules.platform import settings_store

    s: CommsSettings = await settings_store.read(
        db, registry or _registry(), student.org_id, student.school_id, "comms"
    )
    return s


async def _basics(db: AsyncSession, student_id: str) -> tuple[Student, Person, School] | None:
    student = await db.get(Student, uuid.UUID(student_id))
    if student is None or not await module_on(db, student.school_id, "comms"):
        return None
    person = await db.get(Person, student.person_id)
    school = await db.get(School, student.school_id)
    assert person is not None
    assert school is not None
    return student, person, school


def _day(d: str | date) -> str:
    return (d if isinstance(d, date) else date.fromisoformat(d)).strftime("%d/%m/%Y")


@on("student.absent", queue="messages")
async def absence_alert(db: AsyncSession, payload: dict[str, Any]) -> None:
    got = await _basics(db, payload["student_id"])
    if got is None:
        return
    student, person, school = got
    cfg = await _cfg(db, student)
    if not cfg.absence_alerts:
        return
    people = await sender.guardians_of(db, student, False, cfg.default_language)
    await sender.queue(
        db,
        student.org_id,
        student.school_id,
        "absence_alert",
        student.id,
        people,
        {
            "student": person.first_name,
            "school": school.name.get("en", school.code),
            "date": _day(payload["date"]),
        },
        cfg,
        f"absent:{student.id}:{payload['date']}",
    )


@on("student.absence_withdrawn", queue="messages")
async def absence_withdrawn(db: AsyncSession, payload: dict[str, Any]) -> None:
    """Stops an alert that hasn't gone yet. One that went stays as sent."""
    await db.execute(
        update(Message)
        .where(
            Message.student_id == uuid.UUID(payload["student_id"]),
            Message.key == "absence_alert",
            Message.dedupe.like(f"absent:{payload['student_id']}:{payload['date']}:%"),
            Message.status.in_(("queued", "held")),
        )
        .values(status="cancelled", reason="attendance corrected")
    )


@on("fees.payment.received", queue="messages")
async def payment_receipt(db: AsyncSession, payload: dict[str, Any]) -> None:
    got = await _basics(db, payload["student_id"])
    if got is None:
        return
    student, person, school = got
    cfg = await _cfg(db, student)
    if not cfg.payment_receipts:
        return
    people = await sender.guardians_of(db, student, True, cfg.default_language)
    await sender.queue(
        db,
        student.org_id,
        student.school_id,
        "payment_receipt",
        student.id,
        people,
        {
            "student": person.first_name,
            "school": school.name.get("en", school.code),
            "amount": f"Rs {rupees(int(payload['amount']))}",
            "receipt": payload["receipt"],
        },
        cfg,
        f"receipt:{payload['payment_id']}",
    )


async def fee_reminders(db: AsyncSession, school_id: uuid.UUID, today: date, registry: Any) -> int:
    """Invoices due in a few days, and those overdue by a week, once each."""
    from app.modules.fees.models import Invoice

    sent = 0
    org = maybe_tenant()
    if org is None or not await module_on(db, school_id, "comms"):
        return 0
    school = await db.get(School, school_id)
    assert school is not None
    from app.modules.platform import settings_store

    cfg: CommsSettings = await settings_store.read(db, registry, org.org_id, school_id, "comms")
    if not cfg.fee_reminders:
        return 0
    soon = today + timedelta(days=cfg.fee_due_days_before)
    late = today - timedelta(days=cfg.fee_overdue_days_after)
    for key, when in (("fee_due", soon), ("fee_overdue", late)):
        invs = (
            (
                await db.execute(
                    select(Invoice).where(
                        Invoice.school_id == school_id,
                        Invoice.status.in_(("open", "part_paid")),
                        Invoice.due_on == when,
                    )
                )
            )
            .scalars()
            .all()
        )
        for inv in invs:
            student = await db.get(Student, inv.student_id)
            person = await db.get(Person, student.person_id) if student else None
            if student is None or person is None or student.status != "enrolled":
                continue
            people = await sender.guardians_of(db, student, True, cfg.default_language)
            made = await sender.queue(
                db,
                student.org_id,
                school_id,
                key,
                student.id,
                people,
                {
                    "student": person.first_name,
                    "school": school.name.get("en", school.code),
                    "amount": f"Rs {rupees(inv.due)}",
                    "label": inv.label,
                    "date": _day(inv.due_on),
                },
                cfg,
                f"{key}:{inv.id}",
            )
            sent += len(made)
    return sent


async def fee_reminders_all(sessions: async_sessionmaker[AsyncSession], registry: Any) -> int:
    from zoneinfo import ZoneInfo

    from app.modules.fees.models import Invoice

    today = __import__("datetime").datetime.now(ZoneInfo("Asia/Kolkata")).date()
    total = 0
    async with sessions() as db, db.begin():
        orgs = (await db.execute(text("SELECT org_id FROM tenant_route"))).scalars().all()
        for org_id in orgs:
            await db.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_id)})
            with tenant_scope(TenantContext(org_id=org_id)):
                schools = (await db.execute(select(Invoice.school_id).distinct())).scalars()
                for sid in list(schools):
                    total += await fee_reminders(db, sid, today, registry)
        await db.execute(text("SELECT set_config('app.org_id', '', true)"))
    return total
