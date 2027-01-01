"""Fee reports as CSV files for Excel: the day-book, collection by day, defaulters and the
RTE reimbursement claim."""

import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import SCHOOL_TZ, school_date
from app.core.csvout import to_csv
from app.core.pdf import rupees
from app.modules.academic.models import AcademicYear
from app.modules.fees.models import FeeHead, FeeRefund, Invoice, InvoiceLine, Payment
from app.modules.identity.models import Person
from app.modules.people.directory import who
from app.modules.people.models import Guardian, StudentGuardian
from app.modules.people.students import full_name

METHODS = ("cash", "cheque", "upi", "card", "online")


def _r(paise: int) -> str:
    return rupees(paise).replace(",", "")


def _moments(start: date, end: date) -> tuple[datetime, datetime]:
    """From the school's midnight starting `start` to the one after `end`."""
    return (
        datetime.combine(start, time(0), SCHOOL_TZ),
        datetime.combine(end + timedelta(days=1), time(0), SCHOOL_TZ),
    )


async def _movements(
    db: AsyncSession, school_id: uuid.UUID, start: date, end: date
) -> dict[str, list[tuple[date, Any, Payment]]]:
    """Everything that moved money in the days, each on the school's day it happened:
    receipts on the day they were received (a cheque too, while it waits to clear), cheques
    bounced and receipts cancelled on the day that happened, refunds on the day they were
    made (not those that failed), and cheques cleared, which are shown but not added again.
    A day's figures so never change when something happens later."""
    lo, hi = _moments(start, end)
    received = [
        (p.received_on, p, p)
        for p in (
            await db.execute(
                select(Payment)
                .where(
                    Payment.school_id == school_id,
                    Payment.received_on >= start,
                    Payment.received_on <= end,
                )
                .order_by(Payment.received_on, Payment.receipt_number)
            )
        ).scalars()
    ]
    bounced = [
        (p.bounced_on, p, p)
        for p in (
            await db.execute(
                select(Payment).where(
                    Payment.school_id == school_id,
                    Payment.bounced_on >= start,
                    Payment.bounced_on <= end,
                )
            )
        ).scalars()
        if p.bounced_on is not None
    ]
    cancelled = [
        (school_date(p.cancelled_at), p, p)
        for p in (
            await db.execute(
                select(Payment).where(
                    Payment.school_id == school_id,
                    Payment.status == "cancelled",
                    Payment.cancelled_at >= lo,
                    Payment.cancelled_at < hi,
                )
            )
        ).scalars()
        if p.cancelled_at is not None
    ]
    refunds = [
        (school_date(r.created_at), r, p)
        for r, p in (
            await db.execute(
                select(FeeRefund, Payment)
                .join(Payment, Payment.id == FeeRefund.payment_id)
                .where(
                    FeeRefund.school_id == school_id,
                    FeeRefund.status != "failed",
                    FeeRefund.created_at >= lo,
                    FeeRefund.created_at < hi,
                )
            )
        ).all()
    ]
    cleared = [
        (p.cleared_on, p, p)
        for p in (
            await db.execute(
                select(Payment).where(
                    Payment.school_id == school_id,
                    Payment.method == "cheque",
                    Payment.cleared_on >= start,
                    Payment.cleared_on <= end,
                )
            )
        ).scalars()
        if p.cleared_on is not None
    ]
    return {
        "received": received,
        "bounced": bounced,
        "cancelled": cancelled,
        "refunds": refunds,
        "cleared": cleared,
    }


async def day_book(db: AsyncSession, school_id: uuid.UUID, on: date) -> tuple[str, dict[str, Any]]:
    """Every receipt taken on the day, by the day the money or cheque was received, with
    the day's bounced cheques, cancelled receipts and refunds taken off. Cheques that
    cleared on the day are listed below, not added again: they were counted the day they
    came in."""
    m = await _movements(db, school_id, on, on)
    students = {p.student_id for kind in m.values() for _, _, p in kind}
    names = await who(db, students)
    rows: list[list[Any]] = []
    totals: dict[str, int] = defaultdict(int)

    def line(label: str, p: Payment, mode: str, ref: str, status: str, amount: int) -> None:
        n = names.get(p.student_id, {})
        rows.append(
            [
                label,
                n.get("name"),
                n.get("admission"),
                n.get("class"),
                mode,
                ref,
                status,
                _r(amount),
            ]
        )

    for _, p, _ in m["received"]:
        line(p.receipt_number, p, p.method, p.reference or "", p.status, p.amount)
        totals[p.method] += p.amount
    for _, p, _ in m["bounced"]:
        line(
            f"Bounced cheque {p.receipt_number}",
            p,
            p.method,
            p.reference or "",
            "bounced",
            -p.amount,
        )
        totals[p.method] -= p.amount
    for _, p, _ in m["cancelled"]:
        line(
            f"Cancelled {p.receipt_number}",
            p,
            p.method,
            p.cancel_reason or "",
            "cancelled",
            -p.amount,
        )
        totals[p.method] -= p.amount
    for _, r, p in m["refunds"]:
        line(f"Refund on {p.receipt_number}", p, r.method, r.reason, r.status, -r.amount)
        totals[r.method] -= r.amount
    cleared = 0
    for _, p, _ in m["cleared"]:
        line(
            f"Cheque cleared {p.receipt_number}",
            p,
            p.method,
            p.reference or "",
            f"received {p.received_on.strftime('%d/%m/%Y')}, not added again",
            p.amount,
        )
        cleared += p.amount
    for mode in METHODS:
        if totals.get(mode):
            rows.append([f"Total {mode}", "", "", "", mode, "", "", _r(totals[mode])])
    if cleared:
        rows.append(
            ["Cheques cleared today (not added)", "", "", "", "cheque", "", "", _r(cleared)]
        )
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
    return to_csv(header, rows), {
        "receipts": len(m["received"]),
        "net": sum(totals.values()),
        "cheques_cleared": cleared,
    }


async def collection(
    db: AsyncSession, school_id: uuid.UUID, start: date, end: date
) -> tuple[str, dict[str, Any]]:
    """Money received each day by mode, less the day's bounced cheques, cancelled receipts
    and refunds, the same way as the day book. Cheques cleared each day are shown apart and
    are not in the net."""
    m = await _movements(db, school_id, start, end)
    by_day: dict[date, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for d, p, _ in m["received"]:
        by_day[d][p.method] += p.amount
    for d, p, _ in m["bounced"]:
        by_day[d]["bounced"] -= p.amount
    for d, p, _ in m["cancelled"]:
        by_day[d]["cancelled"] -= p.amount
    for d, r, _ in m["refunds"]:
        by_day[d]["refunds"] -= r.amount
    for d, p, _ in m["cleared"]:
        by_day[d]["cleared"] += p.amount
    extra = ("bounced", "cancelled", "refunds")

    def net(v: dict[str, int]) -> int:
        return sum(v.get(k, 0) for k in (*METHODS, *extra))

    rows = []
    for d in sorted(by_day):
        v = by_day[d]
        rows.append(
            [
                d.strftime("%d/%m/%Y"),
                *[_r(v.get(k, 0)) for k in (*METHODS, *extra)],
                _r(v.get("cleared", 0)),
                _r(net(v)),
            ]
        )
    grand = sum(net(v) for v in by_day.values())
    rows.append(
        [
            "Total",
            *[_r(sum(v.get(k, 0) for v in by_day.values())) for k in (*METHODS, *extra)],
            _r(sum(v.get("cleared", 0) for v in by_day.values())),
            _r(grand),
        ]
    )
    header = [
        "Date",
        "Cash",
        "Cheque",
        "UPI",
        "Card",
        "Online",
        "Bounced",
        "Cancelled",
        "Refunds",
        "Cheques cleared (not in net)",
        "Net",
    ]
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


def rte_part(ln: InvoiceLine) -> int:
    """What the RTE waiver itself took off a line. Other concessions on the same line are
    the school's own and aren't claimed. A line from before amounts were kept per code
    counts only when RTE was its one concession."""
    detail = ln.concession_detail or {}
    if detail:
        return int(detail.get("RTE", 0))
    codes = ln.concession_codes or []
    return ln.concession if codes == ["RTE"] else 0


async def rte_claim(
    db: AsyncSession, year: AcademicYear, cap_per_child: int = 0
) -> tuple[str, dict[str, Any]]:
    """What the school waived for RTE seats this year, for the state's reimbursement claim:
    only the RTE waiver's own part of each line, and, where the state sets a per-child amount
    (cap_per_child, paise), no more than that for one pupil."""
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
        part = rte_part(ln)
        if part:
            per[inv.student_id][head.kind] += part
    names = await who(db, set(per))
    kinds = sorted({k for v in per.values() for k in v})

    def claim(v: dict[str, int]) -> int:
        waived = sum(v.values())
        return min(waived, cap_per_child) if cap_per_child else waived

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
                _r(claim(v)),
            ]
        )
    total = sum(sum(v.values()) for v in per.values())
    claimed = sum(claim(v) for v in per.values())
    rows.append(
        [
            "Total",
            "",
            "",
            *[_r(sum(v.get(k, 0) for v in per.values())) for k in kinds],
            _r(total),
            _r(claimed),
        ]
    )
    header = [
        "Student",
        "Admission no.",
        "Class",
        *[k.title() for k in kinds],
        "Waived (Rs)",
        "Claim (Rs)",
    ]
    return to_csv(header, rows), {"students": len(per), "waived": total, "claim": claimed}
