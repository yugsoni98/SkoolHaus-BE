"""Automatic messages: an absence alert when a pupil is marked absent (withdrawn if the
mark is corrected before it goes), a receipt when a payment is taken, fee reminders
a few days before and after a due date, and word that results are published. Each goes
once per event and person."""

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db.tenant import maybe_tenant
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


@on("exams.results.published", queue="messages")
async def results_published(db: AsyncSession, payload: dict[str, Any]) -> None:
    """Tells families their children's results are out: a notice in the app (with a push
    where the app is installed) and, where the school's exam settings pick it, SMS or
    WhatsApp for parents without the app."""
    from app.modules.comms import notices
    from app.modules.platform import settings_store

    school_id = uuid.UUID(payload["school_id"])
    org = maybe_tenant()
    if org is None or not await module_on(db, school_id, "comms"):
        return
    registry = _registry()
    exams = await settings_store.read(db, registry, org.org_id, school_id, "exams")
    if not exams.results_notice:
        return
    cfg: CommsSettings = await settings_store.read(db, registry, org.org_id, school_id, "comms")
    await notices.results_published(
        db,
        uuid.UUID(payload["plan_id"]),
        list(payload.get("section_ids") or []),
        str(payload.get("round") or ""),
        cfg,
        bool(exams.results_by_sms_whatsapp),
    )


async def fee_reminders(db: AsyncSession, school_id: uuid.UUID, today: date, registry: Any) -> int:
    """Invoices due in a few days, and those overdue by a week, once each. Each reminder
    looks back over the days a run may have missed (fee_reminder_catch_up_days), so a night
    the job didn't run doesn't skip anyone; what was sent already is not sent again."""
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
    back = timedelta(days=cfg.fee_reminder_catch_up_days)
    # due soon: from the latest day a missed run would have reminded, but never one already
    # past its due date; overdue: the set number of days late, or up to `back` days more
    windows = (("fee_due", max(soon - back, today), soon), ("fee_overdue", late - back, late))
    for key, first, last in windows:
        invs = (
            (
                await db.execute(
                    select(Invoice)
                    .where(
                        Invoice.school_id == school_id,
                        Invoice.status.in_(("open", "part_paid")),
                        Invoice.due_on >= first,
                        Invoice.due_on <= last,
                    )
                    .order_by(Invoice.due_on, Invoice.id)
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
    """Every school with invoices, each in its own transaction, so one school's error
    doesn't stop the others' reminders."""
    from app.modules.fees.jobs import run_each_school

    out = await run_each_school(sessions, "fee_reminders", registry)
    return int(out["total"])
