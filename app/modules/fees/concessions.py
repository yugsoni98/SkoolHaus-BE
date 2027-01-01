"""Concessions: defined once per school, granted per student and year, approved by someone
other than the person who asked. Students on an RTE seat get the RTE waiver without asking."""

import uuid
from fractions import Fraction
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.http.errors import Conflict, Forbidden, NotFound
from app.modules.audit.writer import audit
from app.modules.fees.models import Concession, StudentConcession
from app.modules.fees.schemas import ConcessionIn, StudentConcessionIn
from app.modules.fees.settings import FeesSettings
from app.modules.people.models import Enrolment, Student

RTE_CODE = "RTE"


async def add(
    db: AsyncSession, org_id: uuid.UUID, body: ConcessionIn, actor_id: uuid.UUID | None
) -> Concession:
    if body.kind == "percent" and body.value > 100:
        raise Conflict("A percent concession is at most 100", code="fees.concession_value")
    row = Concession(
        id=uuid7(),
        org_id=org_id,
        school_id=body.school_id,
        code=body.code,
        name=body.name,
        kind=body.kind,
        value=body.value,
        head_kinds=list(body.head_kinds),
        needs_approval=body.needs_approval,
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict("A concession with that code exists", code="fees.concession_exists") from exc
    await audit(db, "fees.concession.created", target_type="concession", target_id=row.id)
    return row


async def rte(
    db: AsyncSession, org_id: uuid.UUID, school_id: uuid.UUID, heads: list[str]
) -> Concession:
    row = (
        await db.execute(
            select(Concession).where(Concession.school_id == school_id, Concession.code == RTE_CODE)
        )
    ).scalar_one_or_none()
    if row is None:
        row = Concession(
            id=uuid7(),
            org_id=org_id,
            school_id=school_id,
            code=RTE_CODE,
            name="RTE 12(1)(c) free seat",
            kind="percent",
            value=100,
            head_kinds=heads,
            needs_approval=False,
        )
        db.add(row)
        await db.flush()
    return row


async def request(
    db: AsyncSession,
    body: StudentConcessionIn,
    actor_id: uuid.UUID | None,
    settings: FeesSettings | None = None,
) -> StudentConcession:
    student = await db.get(Student, body.student_id)
    c = await db.get(Concession, body.concession_id)
    if student is None or c is None or c.school_id != student.school_id or not c.active:
        raise NotFound(code="record.not_found")
    row = StudentConcession(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        concession_id=c.id,
        year_id=body.year_id,
        reason=body.reason,
        status="pending" if c.needs_approval else "approved",
        created_by=actor_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "This concession is already asked for this year", code="fees.concession_exists"
        ) from exc
    await audit(
        db,
        "fees.concession.requested",
        target_type="student",
        target_id=student.id,
        changes={"concession": c.code, "reason": body.reason, "status": row.status},
    )
    if row.status == "approved":
        await apply_to_open(db, row, actor_id, settings)
    return row


async def decide(
    db: AsyncSession,
    row: StudentConcession,
    approve: bool,
    note: str | None,
    actor_id: uuid.UUID | None,
    two_people: bool,
    settings: FeesSettings | None = None,
) -> StudentConcession:
    if row.status != "pending":
        raise Conflict("Already decided", code="fees.concession_decided")
    if two_people and row.created_by == actor_id:
        raise Forbidden(
            "Someone else must approve a concession you asked for", code="fees.concession_self"
        )
    row.status = "approved" if approve else "rejected"
    row.decided_by, row.decision_note = actor_id, note
    await db.flush()
    await audit(
        db,
        f"fees.concession.{row.status}",
        target_type="student",
        target_id=row.student_id,
        changes={"note": note},
    )
    if row.status == "approved":
        await apply_to_open(db, row, actor_id, settings)
    return row


async def for_student(
    db: AsyncSession,
    student_id: uuid.UUID,
    year_id: uuid.UUID,
    school_id: uuid.UUID,
    org_id: uuid.UUID,
    rte_heads: list[str],
) -> list[Concession]:
    rows = list(
        (
            await db.execute(
                select(Concession)
                .join(StudentConcession, StudentConcession.concession_id == Concession.id)
                .where(
                    StudentConcession.student_id == student_id,
                    StudentConcession.year_id == year_id,
                    StudentConcession.status == "approved",
                )
            )
        ).scalars()
    )
    on_rte = (
        await db.execute(
            select(Enrolment.rte).where(
                Enrolment.student_id == student_id, Enrolment.year_id == year_id
            )
        )
    ).scalar_one_or_none()
    if on_rte and not any(c.code == RTE_CODE for c in rows):
        rows.append(await rte(db, org_id, school_id, rte_heads))
    return rows


def _spread(budget: int, room: dict[int, int]) -> dict[int, int]:
    """Split a fixed amount across lines in proportion to what each still owes; any paise
    left over go to the first lines with room. `budget` is at most the total room."""
    total = sum(room.values())
    parts = {i: budget * r // total for i, r in room.items()}
    rest = budget - sum(parts.values())
    for i in room:
        if rest == 0:
            break
        extra = min(rest, room[i] - parts[i])
        parts[i] += extra
        rest -= extra
    return parts


def ordered(concessions: list[Concession], order: list[str] | None = None) -> list[Concession]:
    """The order concessions are taken in: the RTE waiver first, then percent concessions,
    then fixed amounts; within each, the school's own order (FeesSettings.concession_order),
    and codes it doesn't list after those, by code."""
    rank = {c: n for n, c in enumerate(order or [])}
    return sorted(
        concessions,
        key=lambda c: (
            c.code != RTE_CODE,
            c.kind != "percent",
            rank.get(c.code, len(rank)),
            c.code,
        ),
    )


def apply_lines(
    lines: list[tuple[int, str]],
    concessions: list[Concession],
    instalment_share: int | Fraction = 100,
    mode: str = "in_turn",
    order: list[str] | None = None,
) -> list[tuple[int, list[tuple[str, int]]]]:
    """Net amount and the concession taken, per concession, for each line of one invoice
    (given as amount and head kind). A percent concession comes off every line it covers.
    A fixed concession is an amount per year spread over the instalments by their share
    (a whole number is a percent; a Fraction is the instalment's weight over the total), split
    across the lines it covers, so the invoice takes it once. Never below zero.

    Percent concessions are taken in `ordered` order. With mode "in_turn" each one is worked
    out on what the ones before it left (10% then 20% of 1,000 takes 100, then 180); with
    "on_gross" each is worked out on the line's full amount (100 and 200), until nothing is
    left."""
    share = (
        Fraction(instalment_share, 100) if isinstance(instalment_share, int) else instalment_share
    )
    gross = [amount for amount, _ in lines]
    left = list(gross)
    taken: list[list[tuple[str, int]]] = [[] for _ in lines]
    for c in ordered(concessions, order):
        room = {i: left[i] for i, (_, kind) in enumerate(lines) if kind in c.head_kinds and left[i]}
        if not room:
            continue
        if c.kind == "percent":
            base = gross if mode == "on_gross" else left
            offs = {i: base[i] * c.value // 100 for i in room}
        else:
            offs = _spread(min(int(c.value * share), sum(room.values())), room)
        for i, off in offs.items():
            off = min(off, left[i])
            if off:
                taken[i].append((c.code, off))
                left[i] -= off
    return [(left[i], taken[i]) for i in range(len(lines))]


def apply(
    gross: int, head_kind: str, concessions: list[Concession], instalment_share: int = 100
) -> tuple[int, list[tuple[str, int]]]:
    """One line on its own; see apply_lines."""
    return apply_lines([(gross, head_kind)], concessions, instalment_share)[0]


async def apply_to_open(
    db: AsyncSession,
    row: StudentConcession,
    actor_id: uuid.UUID | None,
    settings: FeesSettings | None = None,
) -> dict[str, int]:
    """A concession approved after invoices were issued: take it off the pupil's invoices of
    that year that aren't void, with a ledger entry for each. An invoice that is then paid
    beyond what it bills gives the extra back as credit, used on other dues: a concession
    given after the pupil has paid in full becomes credit on the account."""
    from app.modules.fees import ledger
    from app.modules.fees.invoices import status_of
    from app.modules.fees.models import FeeHead, Invoice, InvoiceLine
    from app.modules.fees.payments import apply_credit, release

    mode = settings.concession_mode if settings else "in_turn"
    c = await db.get(Concession, row.concession_id)
    assert c is not None
    invs = (
        (
            await db.execute(
                select(Invoice)
                .where(
                    Invoice.student_id == row.student_id,
                    Invoice.year_id == row.year_id,
                    Invoice.status.in_(("open", "part_paid", "paid")),
                    Invoice.structure_id.is_not(None),
                )
                .order_by(Invoice.due_on)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    changed, amount, released = 0, 0, 0
    for inv in invs:
        lines = list(
            (
                await db.execute(
                    select(InvoiceLine, FeeHead.kind)
                    .join(FeeHead, FeeHead.id == InvoiceLine.head_id)
                    .where(InvoiceLine.invoice_id == inv.id)
                    .order_by(InvoiceLine.id)
                )
            ).all()
        )
        todo = [(ln, kind) for ln, kind in lines if c.code not in ln.concession_codes]
        if not todo:
            continue
        share = await instalment_share(db, inv.instalment_id)
        left = [(ln.gross - ln.concession, kind) for ln, kind in todo]
        if c.kind == "percent" and mode == "on_gross":
            gots = [
                min(ln.gross * c.value // 100, room) if kind in c.head_kinds else 0
                for (ln, kind), (room, _) in zip(todo, left, strict=True)
            ]
        else:
            gots = [sum(a for _, a in took) for _, took in apply_lines(left, [c], share)]
        off = 0
        for (ln, _), got in zip(todo, gots, strict=True):
            if got:
                ln.concession += got
                ln.concession_codes = [*ln.concession_codes, c.code]
                ln.concession_detail = {**(ln.concession_detail or {}), c.code: got}
                off += got
        if not off:
            continue
        over = inv.paid - (inv.gross - inv.concession - off + inv.late_fee)
        if over > 0:
            await release(db, inv, over, actor_id)
            released += over
        inv.concession += off
        inv.status = status_of(inv)
        await ledger.post(
            db,
            inv.org_id,
            inv.school_id,
            school_today(),
            f"Concession {c.code} on {inv.number}",
            "concession",
            inv.id,
            [
                ledger.Leg(ledger.concession(c.code), debit=off),
                ledger.Leg(ledger.RECEIVABLE, credit=off, student_id=inv.student_id),
            ],
            actor_id,
        )
        changed += 1
        amount += off
    await db.flush()
    if released:
        await apply_credit(db, row.student_id)
    if changed:
        await audit(
            db,
            "fees.concession.applied_to_invoices",
            target_type="student",
            target_id=row.student_id,
            changes={"concession": c.code, "invoices": changed, "amount": amount},
        )
    return {"invoices": changed, "amount": amount}


async def instalment_share(db: AsyncSession, instalment_id: uuid.UUID | None) -> Fraction:
    """An instalment's weight over the weights of its structure's instalments; a whole
    invoice when it has none."""
    from sqlalchemy import func

    from app.modules.fees.models import FeeInstalment

    inst = await db.get(FeeInstalment, instalment_id) if instalment_id else None
    if inst is None:
        return Fraction(1)
    total = (
        await db.execute(
            select(func.sum(FeeInstalment.weight)).where(
                FeeInstalment.structure_id == inst.structure_id
            )
        )
    ).scalar_one()
    return Fraction(inst.weight, int(total or 1))


def out(row: StudentConcession) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "student_id": str(row.student_id),
        "concession_id": str(row.concession_id),
        "year_id": str(row.year_id),
        "status": row.status,
        "reason": row.reason,
        "decision_note": row.decision_note,
    }
