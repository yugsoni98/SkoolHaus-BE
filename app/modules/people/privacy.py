"""Families' data requests, the copy of a child's data, the consent overview and the APAAR
file.

A family (a linked guardian, or the pupil themselves) can ask for a copy of what the school
holds on the child, a correction, or deletion. Each request gets a due date from the
school's settings, and staff with people.privacy.manage answer it. A copy is built by the
system as a JSON file the family downloads; a correction or deletion is done by staff in
the normal screens and recorded here with what was done, since records such as fees,
results and transfer certificates must be kept."""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.files import storage
from app.core.http.errors import Conflict, ValidationFailed
from app.modules.audit.writer import audit
from app.modules.identity.models import Person
from app.modules.people import documents
from app.modules.people.models import (
    ConsentRecord,
    DataRequest,
    Enrolment,
    Guardian,
    Student,
    StudentGuardian,
)
from app.modules.people.students import enrolment_out, full_name, student_values

KINDS = ("copy", "correction", "erasure")
OPEN_PER_KIND = 1  # one open request of each kind per child and account at a time


def request_out(r: DataRequest, name: str | None = None) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "student_id": str(r.student_id),
        "student": name,
        "kind": r.kind,
        "detail": r.detail,
        "status": r.status,
        "due_on": r.due_on.isoformat(),
        "overdue": r.status == "open" and r.due_on < school_today(),
        "response": r.response,
        "decided_at": r.decided_at.isoformat() if r.decided_at else None,
        "has_copy": r.copy_file_id is not None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


async def ask(
    db: AsyncSession,
    student: Student,
    account_id: uuid.UUID,
    kind: str,
    detail: str | None,
    days: int,
) -> DataRequest:
    if kind not in KINDS:
        raise ValidationFailed("Unknown kind of request", code="people.data_request_kind")
    if kind in ("correction", "erasure") and not (detail or "").strip():
        raise ValidationFailed(
            "Say what should be corrected or deleted", code="people.data_request_detail"
        )
    open_now = (
        await db.execute(
            select(func.count()).where(
                DataRequest.student_id == student.id,
                DataRequest.account_id == account_id,
                DataRequest.kind == kind,
                DataRequest.status == "open",
            )
        )
    ).scalar_one()
    if open_now >= OPEN_PER_KIND:
        raise Conflict("A request like this is already open", code="people.data_request_open")
    r = DataRequest(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        account_id=account_id,
        kind=kind,
        detail=(detail or "").strip() or None,
        due_on=school_today() + timedelta(days=days),
        created_by=account_id,
    )
    db.add(r)
    await db.flush()
    await audit(
        db,
        "people.data_request.asked",
        target_type="student",
        target_id=student.id,
        changes={"kind": kind, "request_id": str(r.id)},
    )
    return r


async def decide(
    db: AsyncSession, r: DataRequest, status: str, response: str, actor_id: uuid.UUID
) -> DataRequest:
    if r.status != "open":
        raise Conflict("This request is already answered", code="people.data_request_closed")
    if status not in ("done", "refused"):
        raise ValidationFailed("Answer with done or refused", code="people.data_request_status")
    if not response.strip():
        raise ValidationFailed("Write what was done, or why not", code="people.data_request_reply")
    if r.kind == "copy" and status == "done" and r.copy_file_id is None:
        raise Conflict("Prepare the copy first", code="people.data_request_no_copy")
    r.status, r.response = status, response.strip()
    r.decided_by, r.decided_at, r.updated_by = actor_id, datetime.now(UTC), actor_id
    await db.flush()
    await audit(
        db,
        "people.data_request.answered",
        target_type="student",
        target_id=r.student_id,
        changes={"kind": r.kind, "status": status, "request_id": str(r.id)},
    )
    return r


def _plain(v: Any) -> Any:
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


async def data_copy(db: AsyncSession, student: Student) -> dict[str, Any]:
    """What the school holds on the child, in plain JSON. Other guardians' contact details
    and staff-only notes are left out; Aadhaar shows its last four digits only."""
    from app.core.modules.guard import module_on

    person = await db.get(Person, student.person_id)
    assert person is not None
    profile = {k: _plain(v) for k, v in student_values(student, person).items()}
    links = (
        await db.execute(
            select(StudentGuardian, Guardian, Person)
            .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
            .join(Person, Person.id == Guardian.person_id)
            .where(StudentGuardian.student_id == student.id)
        )
    ).all()
    enrolments = (
        (await db.execute(select(Enrolment).where(Enrolment.student_id == student.id)))
        .scalars()
        .all()
    )
    out: dict[str, Any] = {
        "made_on": datetime.now(UTC).isoformat(),
        "student": profile,
        "guardians": [{"name": full_name(p), "relation": link.relation} for link, _g, p in links],
        "enrolments": [enrolment_out(e) for e in enrolments],
        "consents": (await documents.consents(db, student.id)),
    }
    if await module_on(db, student.school_id, "attendance"):
        from app.modules.attendance.models import AttendanceMark

        rows = await db.execute(
            select(AttendanceMark.mark, func.count())
            .where(AttendanceMark.student_id == student.id)
            .group_by(AttendanceMark.mark)
        )
        out["attendance_marks"] = {m: n for m, n in rows.all()}
    if await module_on(db, student.school_id, "fees"):
        from app.modules.fees import invoices, payments
        from app.modules.fees.models import Invoice, Payment

        out["fee_invoices"] = [
            invoices.invoice_out(i)
            for i in (
                await db.execute(select(Invoice).where(Invoice.student_id == student.id))
            ).scalars()
        ]
        out["fee_payments"] = [
            payments.payment_out(x)
            for x in (
                await db.execute(select(Payment).where(Payment.student_id == student.id))
            ).scalars()
        ]
    if await module_on(db, student.school_id, "exams"):
        from app.modules.exams import service as exams
        from app.modules.exams.models import AssessmentPlan, ExamResult

        out["results"] = [
            {"plan": p.name, **exams.result_out(r)}
            for r, p in (
                await db.execute(
                    select(ExamResult, AssessmentPlan)
                    .join(AssessmentPlan, AssessmentPlan.id == ExamResult.plan_id)
                    .where(ExamResult.student_id == student.id, ExamResult.published.is_(True))
                )
            ).all()
        ]
    plain: dict[str, Any] = json.loads(json.dumps(out, default=_plain))
    return plain


async def prepare_copy(
    db: AsyncSession, r: DataRequest, student: Student, actor_id: uuid.UUID
) -> DataRequest:
    if r.kind != "copy" or r.status != "open":
        raise Conflict(
            "Only an open copy request gets a data copy", code="people.data_request_kind"
        )
    data = json.dumps(await data_copy(db, student), ensure_ascii=False, indent=2).encode()
    f = await storage.save_generated(
        db,
        r.org_id,
        r.school_id,
        data,
        f"data-copy-{student.admission_number.replace('/', '-')}.json",
        "application/json",
        actor_id,
    )
    r.copy_file_id, r.updated_by = f.id, actor_id
    await db.flush()
    await audit(
        db,
        "people.data_request.copy_made",
        target_type="student",
        target_id=student.id,
        changes={"request_id": str(r.id)},
        sensitive=frozenset({"identity"}),
    )
    return r


# Consents across the school -------------------------------------------------------------


async def consent_table(
    db: AsyncSession, school_id: uuid.UUID, year_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Every enrolled student this year with the latest answer for each purpose."""
    rows = (
        await db.execute(
            select(Student, Person, Enrolment)
            .join(Person, Person.id == Student.person_id)
            .join(Enrolment, Enrolment.student_id == Student.id)
            .where(Student.school_id == school_id, Enrolment.year_id == year_id)
            .order_by(Person.first_name, Person.last_name)
        )
    ).all()
    ids = [s.id for s, _, _ in rows]
    latest: dict[uuid.UUID, dict[str, bool]] = {i: {} for i in ids}
    if ids:
        for c in (
            await db.execute(
                select(ConsentRecord)
                .where(ConsentRecord.student_id.in_(ids))
                .order_by(ConsentRecord.created_at, ConsentRecord.id)
            )
        ).scalars():
            latest[c.student_id][c.purpose] = c.given
    return [
        {
            "student_id": str(s.id),
            "name": full_name(p),
            "admission_number": s.admission_number,
            "section_id": str(e.section_id),
            "consents": {k: latest[s.id].get(k) for k in documents.PURPOSES},
        }
        for s, p, e in rows
    ]


# APAAR ----------------------------------------------------------------------------------

APAAR_COLUMNS = (
    "admission_number",
    "student_name",
    "name_as_aadhaar",
    "date_of_birth",
    "gender",
    "mother_name",
    "father_name",
    "pen",
    "aadhaar_last4",
    "apaar_consent",
    "apaar_id",
    "missing",
)


async def apaar_table(
    db: AsyncSession, school_id: uuid.UUID, year_id: uuid.UUID
) -> list[list[Any]]:
    """One row per student with what APAAR ID creation asks for and what is still missing.
    The school creates the IDs on the UDISE+ portal; this file is its checklist."""
    rows = (
        await db.execute(
            select(Student, Person)
            .join(Person, Person.id == Student.person_id)
            .join(Enrolment, Enrolment.student_id == Student.id)
            .where(Student.school_id == school_id, Enrolment.year_id == year_id)
            .order_by(Person.first_name, Person.last_name)
        )
    ).all()
    consents = {
        c["student_id"]: c["consents"].get("apaar")
        for c in await consent_table(db, school_id, year_id)
    }
    parents: dict[uuid.UUID, dict[str, str]] = {}
    links = await db.execute(
        select(StudentGuardian.student_id, StudentGuardian.relation, Person)
        .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
        .join(Person, Person.id == Guardian.person_id)
        .where(StudentGuardian.student_id.in_([s.id for s, _ in rows]))
    )
    for sid, rel, p in links.all():
        parents.setdefault(sid, {}).setdefault(rel, full_name(p))
    out: list[list[Any]] = []
    for s, p in rows:
        given = consents.get(str(s.id))
        mum, dad = parents.get(s.id, {}).get("mother"), parents.get(s.id, {}).get("father")
        missing = [
            label
            for label, ok in (
                ("name as on Aadhaar", s.name_as_aadhaar),
                ("Aadhaar", s.aadhaar_last4),
                ("date of birth", p.birth_date),
                ("gender", p.gender),
                ("a parent's name", mum or dad),
                ("parent's consent", given is True),
            )
            if not ok
        ]
        out.append(
            [
                s.admission_number,
                full_name(p),
                s.name_as_aadhaar,
                p.birth_date.isoformat() if p.birth_date else None,
                p.gender,
                mum,
                dad,
                s.pen,
                s.aadhaar_last4,
                "given" if given is True else "refused" if given is False else "not asked",
                s.apaar_id,
                "; ".join(missing) if not s.apaar_id else "",
            ]
        )
    return out


async def apaar_import(
    db: AsyncSession, school_id: uuid.UUID, rows: list[list[str]], save: bool
) -> dict[str, Any]:
    """APAAR IDs back from the UDISE+ portal: admission number and APAAR ID per row. Every
    row is checked first; nothing is saved unless all of them pass."""
    from app.modules.people.students import set_identity

    if not rows:
        raise ValidationFailed("The file is empty", code="people.apaar_file")
    head = [h.strip().lower().replace(" ", "_") for h in rows[0]]
    if "admission_number" not in head or "apaar_id" not in head:
        raise ValidationFailed(
            "The file needs admission_number and apaar_id columns", code="people.apaar_file"
        )
    a, b = head.index("admission_number"), head.index("apaar_id")
    problems: list[dict[str, Any]] = []
    todo: list[tuple[Student, str]] = []
    seen: set[str] = set()
    for n, row in enumerate(rows[1:], start=2):
        adm = (row[a] if a < len(row) else "").strip()
        apaar = "".join((row[b] if b < len(row) else "").split())
        if not adm and not apaar:
            continue
        if not apaar.isdigit() or len(apaar) != 12:
            problems.append({"row": n, "problem": "APAAR ID should be 12 digits"})
            continue
        if apaar in seen:
            problems.append({"row": n, "problem": "The same APAAR ID is in the file twice"})
            continue
        seen.add(apaar)
        st = (
            await db.execute(
                select(Student).where(
                    Student.school_id == school_id, Student.admission_number == adm
                )
            )
        ).scalar_one_or_none()
        if st is None:
            problems.append({"row": n, "problem": f"No student with admission number {adm}"})
            continue
        if st.apaar_id and st.apaar_id != apaar:
            problems.append({"row": n, "problem": "This student already has another APAAR ID"})
            continue
        todo.append((st, apaar))
    if save and not problems:
        for st, apaar in todo:
            if st.apaar_id != apaar:
                await set_identity(db, st, None, False, None, None, apaar)
    return {"rows": len(todo), "problems": problems, "saved": bool(save and not problems)}
