"""Bank statement matching: the school's bank statement (CSV) against the receipts we hold.

Nothing is changed here. Each money-in line of the statement is paired with at most one
receipt, and the office then clears cheques or chases the rest by hand:

- matched: the receipt's reference (cheque number, UPI or card reference) is on the line and
  the amounts agree
- likely: no reference, but exactly one receipt of that amount within a few days
- unmatched: nothing fits
Receipts in the statement's dates that no line took are listed too, such as a cheque that
never reached the bank.
"""

import csv
import io
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import ValidationFailed
from app.modules.fees.models import Payment

MAX_BYTES = 1024 * 1024
MAX_LINES = 5000
BANKED = ("cheque", "upi", "card")  # cash and online payments reach the bank another way
DAYS_LIKELY = 3

_DATE = ("txn date", "transaction date", "value date", "date", "tran date", "posting date")
_TEXT = ("narration", "description", "particulars", "remarks", "details", "transaction details")
_REF = ("chq", "cheque", "ref", "reference", "utr", "instrument")
_CREDIT = ("credit", "deposit", "cr amount", "amount cr", "credit amount", "deposits")
_DEBIT = ("debit", "withdrawal", "dr amount", "amount dr", "debit amount", "withdrawals")
_FORMATS = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%Y-%m-%d",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d-%b-%y",
    "%d %b %y",
    "%d.%m.%Y",
)


@dataclass
class Line:
    row: int
    on: date
    text: str
    ref: str
    credit: int
    debit: int


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _pick(header: list[str], names: tuple[str, ...], used: set[int]) -> int | None:
    lowered = [h.strip().lower() for h in header]
    for name in names:
        for i, h in enumerate(lowered):
            if i not in used and h == name:
                return i
    for name in names:
        for i, h in enumerate(lowered):
            if i not in used and name in h:
                return i
    return None


def _day(s: str) -> date | None:
    s = s.strip()
    for f in _FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    return None


def _paise(s: str) -> int:
    s = s.strip().replace(",", "").replace("₹", "").replace("INR", "").strip()
    s = re.sub(r"\s*(cr|dr)\.?$", "", s, flags=re.I)
    if not s or s in ("-", "--"):
        return 0
    try:
        return round(float(s) * 100)
    except ValueError:
        return 0


def parse(raw: bytes) -> list[Line]:
    """Finds the header row among the bank's preamble lines, then reads the dated lines."""
    if len(raw) > MAX_BYTES:
        raise ValidationFailed("The statement is over 1 MB", code="fees.statement_size")
    text = raw.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    at = -1
    for i, header in enumerate(rows[:40]):
        used: set[int] = set()
        cols: dict[str, int | None] = {}
        for key, names in (
            ("date", _DATE),
            ("credit", _CREDIT),
            ("debit", _DEBIT),
            ("ref", _REF),
            ("text", _TEXT),
        ):
            cols[key] = _pick(header, names, used)
            if cols[key] is not None:
                used.add(cols[key])  # type: ignore[arg-type]
        if cols["date"] is not None and cols["credit"] is not None:
            at = i
            break
    else:
        raise ValidationFailed(
            "Couldn't find the date and credit columns. Save the statement as CSV with its "
            "header row.",
            code="fees.statement_columns",
        )

    def cell(r: list[str], key: str) -> str:
        i = cols[key]
        return r[i] if i is not None and i < len(r) else ""

    out = []
    for n, r in enumerate(rows[at + 1 :], start=at + 2):
        on = _day(cell(r, "date"))
        if on is None:
            continue  # a total, a blank or a page footer
        out.append(
            Line(
                n,
                on,
                cell(r, "text").strip()[:200],
                cell(r, "ref").strip()[:80],
                _paise(cell(r, "credit")),
                _paise(cell(r, "debit")),
            )
        )
        if len(out) > MAX_LINES:
            raise ValidationFailed("The statement has over 5000 lines", code="fees.statement_size")
    if not out:
        raise ValidationFailed("No dated lines in the statement", code="fees.statement_empty")
    return out


def _pay_out(p: Payment) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "receipt_number": p.receipt_number,
        "student_id": str(p.student_id),
        "method": p.method,
        "amount": p.amount,
        "received_on": p.received_on.isoformat(),
        "reference": p.reference,
        "status": p.status,
    }


def _has_ref(p: Payment, line: Line) -> bool:
    ref = _norm(p.reference or "")
    if len(ref) < 4:
        return False
    return (
        ref in _norm(line.text)
        or ref in _norm(line.ref)
        or (bool(_norm(line.ref)) and _norm(line.ref) in ref and len(_norm(line.ref)) >= 6)
    )


async def match(db: AsyncSession, school_id: uuid.UUID, raw: bytes) -> dict[str, Any]:
    lines = parse(raw)
    first, last = min(x.on for x in lines), max(x.on for x in lines)
    pays = list(
        (
            await db.execute(
                select(Payment).where(
                    Payment.school_id == school_id,
                    Payment.method.in_(BANKED),
                    Payment.received_on >= first - timedelta(days=10),
                    Payment.received_on <= last,
                )
            )
        ).scalars()
    )
    taken: set[uuid.UUID] = set()
    results: list[dict[str, Any]] = []
    credits = [x for x in lines if x.credit > 0]
    picked: dict[int, tuple[str, Payment | None]] = {}
    # First pass: reference and amount both agree.
    for x in credits:
        for p in pays:
            if p.id not in taken and p.amount == x.credit and _has_ref(p, x):
                picked[x.row] = ("matched", p)
                taken.add(p.id)
                break
    # Second pass: only one receipt of that amount near that day.
    for x in credits:
        if x.row in picked:
            continue
        near = [
            p
            for p in pays
            if p.id not in taken
            and p.amount == x.credit
            and -1 <= (x.on - p.received_on).days <= DAYS_LIKELY + 7 * (p.method == "cheque")
        ]
        if len(near) == 1:
            picked[x.row] = ("likely", near[0])
            taken.add(near[0].id)
    for x in credits:
        kind, hit = picked.get(x.row, ("unmatched", None))
        results.append(
            {
                "row": x.row,
                "on": x.on.isoformat(),
                "text": x.text,
                "ref": x.ref,
                "amount": x.credit,
                "result": kind,
                "payment": _pay_out(hit) if hit else None,
                "can_clear": bool(hit and hit.method == "cheque" and hit.status == "pending"),
            }
        )
    missing = [
        _pay_out(p)
        for p in sorted(pays, key=lambda p: (p.received_on, p.receipt_number))
        if p.id not in taken
        and first <= p.received_on <= last
        and p.status in ("pending", "cleared")
    ]
    counts = {
        k: sum(1 for r in results if r["result"] == k) for k in ("matched", "likely", "unmatched")
    }
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "credits": len(credits),
        "money_in": sum(x.credit for x in credits),
        "debits": sum(1 for x in lines if x.debit > 0),
        **counts,
        "lines": results,
        "receipts_not_in_statement": missing,
    }
