"""Fee reports as CSV files for Excel: the day-book, collection by day, defaulters and the
RTE reimbursement claim."""

import uuid
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csvout import to_csv
from app.core.pdf import rupees
from app.modules.academic.models import AcademicYear, SchoolClass, Section
from app.modules.fees.models import FeeHead, FeeRefund, Invoice, InvoiceLine, Payment
from app.modules.identity.models import Person
from app.modules.people.models import Enrolment, Guardian, Student, StudentGuardian
from app.modules.people.students import full_name

METHODS = ("cash", "cheque", "upi", "card", "online")


async def who(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, dict[str, str]]:
    """Name, admission number and current class of each student."""
    if not ids:
        return {}
    out: dict[uuid.UUID, dict[str, str]] = {}
    for s, p in (
        await db.execute(
            select(Student, Person)
            .join(Person, Person.id == Student.person_id)
            .where(Student.id.in_(ids))
        )
    ).all():
        out[s.id] = {"name": full_name(p), "admission": s.admission_number, "class": ""}
    for e, c, sec in (
        await db.execute(
            select(Enrolment, SchoolClass, Section)
            .join(SchoolClass, SchoolClass.id == Enrolment.class_id)
            .join(Section, Section.id == Enrolment.section_id)
            .join(AcademicYear, AcademicYear.id == Enrolment.year_id)
            .where(Enrolment.student_id.in_(ids))
            .order_by(AcademicYear.start_date)
        )
    ).all():
        out[e.student_id]["class"] = (sec.display_name or {}).get("en") or c.name.get("en", "")
    return out


def _r(paise: int) -> str:
    return rupees(paise).replace(",", "")


async def day_book(db: AsyncSession, school_id: uuid.UUID, on: date) -> tuple[str, dict[str, Any]]:
    pays = (
        (
            await db.execute(
                select(Payment)
                .where(Payment.school_id == school_id, Payment.received_on == on)
                .order_by(Payment.receipt_number)
            )
        )
        .scalars()
        .all()
    )
    found = (
        await db.execute(
            select(FeeRefund, Payment)
            .join(Payment, Payment.id == FeeRefund.payment_id)
            .where(FeeRefund.school_id == school_id)
        )
    ).all()
    refunds = [(r, p) for r, p in found if r.created_at.date() == on]
    names = await who(db, {p.student_id for p in pays} | {p.student_id for _, p in refunds})
    rows: list[list[Any]] = []
    totals: dict[str, int] = defaultdict(int)
    for p in pays:
        n = names.get(p.student_id, {})
        counted = p.status in ("cleared", "refunded")
        rows.append(
            [
                p.receipt_number,
                n.get("name"),
                n.get("admission"),
                n.get("class"),
                p.method,
                p.reference or "",
                p.status,
                _r(p.amount),
            ]
        )
        if counted:
            totals[p.method] += p.amount
    for r, p in refunds:
        n = names.get(p.student_id, {})
        rows.append(
            [
                f"Refund on {p.receipt_number}",
                n.get("name"),
                n.get("admission"),
                n.get("class"),
                r.method,
                r.reason,
                r.status,
                _r(-r.amount),
            ]
        )
        totals[r.method] -= r.amount
    for m in METHODS:
        if totals.get(m):
            rows.append([f"Total {m}", "", "", "", m, "", "", _r(totals[m])])
    rows.append(["Total", "", "", "", "", "", "", _r(sum(totals.values()))])
    header = [
        "Receipt",
        "Student",
        "Admission no.",
        "Class",
        "Mode",
        "Reference",
        "Status",
        "Amount (Rs)",
    ]
    return to_csv(header, rows), {"receipts": len(pays), "net": sum(totals.values())}


async def collection(
    db: AsyncSession, school_id: uuid.UUID, start: date, end: date
) -> tuple[str, dict[str, Any]]:
    by_day: dict[date, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for p in (
        await db.execute(
            select(Payment).where(
                Payment.school_id == school_id,
                Payment.received_on >= start,
                Payment.received_on <= end,
                Payment.status.in_(("cleared", "refunded")),
            )
        )
    ).scalars():
        by_day[p.received_on][p.method] += p.amount
    for r in (
        await db.execute(select(FeeRefund).where(FeeRefund.school_id == school_id))
    ).scalars():
        d = r.created_at.date()
        if start <= d <= end:
            by_day[d]["refunds"] -= r.amount
    rows = []
    grand = 0
    for d in sorted(by_day):
        v = by_day[d]
        net = sum(v.values())
        grand += net
        rows.append(
            [
                d.strftime("%d/%m/%Y"),
                *[_r(v.get(m, 0)) for m in METHODS],
                _r(v.get("refunds", 0)),
                _r(net),
            ]
        )
    rows.append(
        [
            "Total",
            *[_r(sum(by_day[d].get(m, 0) for d in by_day)) for m in METHODS],
            _r(sum(by_day[d].get("refunds", 0) for d in by_day)),
            _r(grand),
        ]
    )
    header = ["Date", "Cash", "Cheque", "UPI", "Card", "Online", "Refunds", "Net"]
    return to_csv(header, rows), {"days": len(by_day), "net": grand}


async def defaulters(
    db: AsyncSession, school_id: uuid.UUID, as_of: date, min_days: int, with_phone: bool
) -> tuple[str, dict[str, Any]]:
    invs = (
        (
            await db.execute(
                select(Invoice).where(
                    Invoice.school_id == school_id,
                    Invoice.status.in_(("open", "part_paid")),
                    Invoice.due_on < as_of,
                )
            )
        )
        .scalars()
        .all()
    )
    per: dict[uuid.UUID, list[Invoice]] = defaultdict(list)
    for i in invs:
        if (as_of - i.due_on).days >= min_days:
            per[i.student_id].append(i)
    names = await who(db, set(per))
    contact: dict[uuid.UUID, tuple[str, str]] = {}
    if per:
        for link, g, p in (
            await db.execute(
                select(StudentGuardian, Guardian, Person)
                .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
                .join(Person, Person.id == Guardian.person_id)
                .where(StudentGuardian.student_id.in_(per), StudentGuardian.is_primary.is_(True))
            )
        ).all():
            phone = str(g.phones[0]) if g.phones and with_phone else ""
            contact[link.student_id] = (full_name(p), phone)
    rows = []
    for sid, items in sorted(per.items(), key=lambda kv: -sum(i.due for i in kv[1])):
        n = names.get(sid, {})
        oldest = min(i.due_on for i in items)
        guardian, phone = contact.get(sid, ("", ""))
        rows.append(
            [
                n.get("name"),
                n.get("admission"),
                n.get("class"),
                guardian,
                phone,
                len(items),
                oldest.strftime("%d/%m/%Y"),
                (as_of - oldest).days,
                _r(sum(i.due for i in items)),
            ]
        )
    header = [
        "Student",
        "Admission no.",
        "Class",
        "Primary guardian",
        "Phone",
        "Invoices",
        "Oldest due",
        "Days overdue",
        "Overdue (Rs)",
    ]
    total = sum(i.due for items in per.values() for i in items)
    return to_csv(header, rows), {"students": len(per), "overdue": total}


async def rte_claim(db: AsyncSession, year: AcademicYear) -> tuple[str, dict[str, Any]]:
    """What the school waived for RTE seats this year, for the state's reimbursement claim."""
    lines = (
        await db.execute(
            select(InvoiceLine, Invoice, FeeHead)
            .join(Invoice, Invoice.id == InvoiceLine.invoice_id)
            .join(FeeHead, FeeHead.id == InvoiceLine.head_id)
            .where(Invoice.year_id == year.id, Invoice.status != "cancelled")
        )
    ).all()
    per: dict[uuid.UUID, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for ln, inv, head in lines:
        if "RTE" in (ln.concession_codes or []):
            per[inv.student_id][head.kind] += ln.concession
    names = await who(db, set(per))
    kinds = sorted({k for v in per.values() for k in v})
    rows = []
    for sid, v in sorted(per.items(), key=lambda kv: names.get(kv[0], {}).get("name") or ""):
        n = names.get(sid, {})
        rows.append(
            [
                n.get("name"),
                n.get("admission"),
                n.get("class"),
                *[_r(v.get(k, 0)) for k in kinds],
                _r(sum(v.values())),
            ]
        )
    total = sum(sum(v.values()) for v in per.values())
    rows.append(
        ["Total", "", "", *[_r(sum(v.get(k, 0) for v in per.values())) for k in kinds], _r(total)]
    )
    header = ["Student", "Admission no.", "Class", *[k.title() for k in kinds], "Waived (Rs)"]
    return to_csv(header, rows), {"students": len(per), "waived": total}
