"""Double-entry ledger. Every money event posts one journal whose debits equal its credits;
journals are append-only in the database, so a correction is a new journal."""

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.modules.fees.models import Journal, JournalLine

RECEIVABLE = "receivable"
CASH, BANK, GATEWAY = "cash", "bank", "gateway_clearing"
LATE_FEE = "income:late_fee"
CHEQUES = "cheques_in_hand"
REFUNDS = "refunds_paid"
# Money refunded on a cheque that later bounced, until it is billed back to the family
BOUNCED_REFUNDS = "bounced_refunds"


def income(head_code: str) -> str:
    return f"income:{head_code}"


def concession(code: str) -> str:
    return f"concession:{code}"


@dataclass(frozen=True)
class Leg:
    account: str
    debit: int = 0
    credit: int = 0
    student_id: uuid.UUID | None = None


class Unbalanced(RuntimeError):
    pass


async def post(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    on: date,
    memo: str,
    source_type: str,
    source_id: uuid.UUID,
    legs: list[Leg],
    actor_id: uuid.UUID | None = None,
) -> Journal | None:
    legs = [leg for leg in legs if leg.debit or leg.credit]
    if not legs:
        return None
    if any(leg.debit < 0 or leg.credit < 0 or (leg.debit and leg.credit) for leg in legs):
        raise Unbalanced("each leg is one positive side")
    if sum(leg.debit for leg in legs) != sum(leg.credit for leg in legs):
        raise Unbalanced(f"journal for {source_type} does not balance")
    j = Journal(
        id=uuid7(),
        org_id=org_id,
        school_id=school_id,
        on=on,
        memo=memo[:200],
        source_type=source_type,
        source_id=source_id,
        created_by=actor_id,
    )
    db.add(j)
    await db.flush()
    for leg in legs:
        db.add(
            JournalLine(
                id=uuid7(),
                org_id=org_id,
                school_id=school_id,
                journal_id=j.id,
                account=leg.account,
                debit=leg.debit,
                credit=leg.credit,
                student_id=leg.student_id,
            )
        )
    await db.flush()
    return j


async def reverse(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    on: date,
    memo: str,
    source_type: str,
    source_id: uuid.UUID,
    of_types: tuple[str, ...],
    actor_id: uuid.UUID | None = None,
) -> Journal | None:
    """The mirror of every journal of these kinds posted for one source: what was debited is
    credited and the other way round, account by account and student by student."""
    rows = (
        await db.execute(
            select(
                JournalLine.account,
                JournalLine.student_id,
                func.sum(JournalLine.debit - JournalLine.credit),
            )
            .join(Journal, Journal.id == JournalLine.journal_id)
            .where(Journal.source_id == source_id, Journal.source_type.in_(of_types))
            .group_by(JournalLine.account, JournalLine.student_id)
        )
    ).all()
    legs = [
        Leg(a, credit=int(v), student_id=sid) if v > 0 else Leg(a, debit=-int(v), student_id=sid)
        for a, sid, v in rows
        if v
    ]
    return await post(db, org_id, school_id, on, memo, source_type, source_id, legs, actor_id)


async def student_balance(db: AsyncSession, student_id: uuid.UUID) -> int:
    """What the student owes (positive) or has paid ahead (negative)."""
    total = (
        await db.execute(
            select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0)).where(
                JournalLine.account == RECEIVABLE, JournalLine.student_id == student_id
            )
        )
    ).scalar_one()
    return int(total)


async def trial_balance(db: AsyncSession, school_id: uuid.UUID) -> dict[str, int]:
    rows = (
        await db.execute(
            select(JournalLine.account, func.sum(JournalLine.debit - JournalLine.credit))
            .where(JournalLine.school_id == school_id)
            .group_by(JournalLine.account)
        )
    ).all()
    return {a: int(v) for a, v in rows}
