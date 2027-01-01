"""Documents for students, guardians, staff and applications, and consent records."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import school_today
from app.core.db.ids import uuid7
from app.core.files import storage
from app.core.http.errors import NotFound, ValidationFailed
from app.modules.audit.writer import audit
from app.modules.people.models import ConsentRecord, Enrolment, PersonDocument, Student

KINDS = (
    "birth_certificate",
    "transfer_certificate",
    "aadhaar",
    "caste_certificate",
    "income_certificate",
    "ews_certificate",
    "disability_certificate",
    "photo",
    "previous_marksheet",
    "medical",
    "address_proof",
    "qualification",
    "police_verification",
    "other",
)
PURPOSES = ("apaar", "photo_public", "third_party_sharing", "marketing", "whatsapp")
# What a student's checklist asks for; a transfer certificate only when they came from
# another school. Up to class 8 a missing one never blocks enrolment (RTE sections 5 and 14).
STUDENT_NEEDS = ("birth_certificate", "photo")


async def upload(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    subject_type: str,
    subject_id: uuid.UUID,
    kind: str,
    data: bytes,
    name: str | None,
    actor_id: uuid.UUID | None,
) -> PersonDocument:
    if kind not in KINDS:
        raise ValidationFailed("Unknown document kind", code="people.document_kind")
    f = await storage.save(db, org_id, school_id, data, name, actor_id)
    row = PersonDocument(
        id=uuid7(),
        org_id=org_id,
        school_id=school_id,
        subject_type=subject_type,
        subject_id=subject_id,
        kind=kind,
        file_id=f.id,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    if subject_type == "student" and kind == "photo":
        student = await db.get(Student, subject_id)
        if student is not None:
            student.photo_file_id = f.id
    await audit(
        db,
        "people.document.uploaded",
        target_type=subject_type,
        target_id=subject_id,
        changes={"kind": kind, "document_id": str(row.id), "size": f.size},
    )
    return row


async def decide(
    db: AsyncSession, row: PersonDocument, status: str, note: str | None, actor_id: uuid.UUID | None
) -> PersonDocument:
    if status == "rejected" and not note:
        raise ValidationFailed("Say why the document was rejected", code="people.document_reason")
    row.status, row.note = status, note
    row.verified_by, row.verified_at = actor_id, school_today()
    await db.flush()
    await audit(
        db,
        f"people.document.{status}",
        target_type=row.subject_type,
        target_id=row.subject_id,
        changes={"kind": row.kind, "note": note},
    )
    return row


async def get(db: AsyncSession, document_id: uuid.UUID) -> PersonDocument:
    row = await db.get(PersonDocument, document_id)
    if row is None:
        raise NotFound(code="record.not_found")
    return row


async def for_subject(
    db: AsyncSession, subject_type: str, subject_id: uuid.UUID
) -> list[PersonDocument]:
    rows = await db.execute(
        select(PersonDocument)
        .where(PersonDocument.subject_type == subject_type, PersonDocument.subject_id == subject_id)
        .order_by(PersonDocument.created_at)
    )
    return list(rows.scalars())


async def student_checklist(db: AsyncSession, student: Student) -> list[dict[str, Any]]:
    docs = await for_subject(db, "student", student.id)
    first = (
        await db.execute(
            select(Enrolment.previous_status)
            .where(Enrolment.student_id == student.id)
            .order_by(Enrolment.joined_on)
            .limit(1)
        )
    ).scalar_one_or_none()
    needs = list(STUDENT_NEEDS) + (["transfer_certificate"] if first == "other_school" else [])
    out = []
    for kind in needs:
        have = [d for d in docs if d.kind == kind and d.status != "rejected"]
        status = (
            "pending"
            if not have
            else ("verified" if any(d.status == "verified" for d in have) else "received")
        )
        out.append({"kind": kind, "status": status})
    return out


def document_out(d: PersonDocument) -> dict[str, Any]:
    return {
        "id": str(d.id),
        "subject_type": d.subject_type,
        "subject_id": str(d.subject_id),
        "kind": d.kind,
        "status": d.status,
        "note": d.note,
        "verified_at": d.verified_at.isoformat() if d.verified_at else None,
        "uploaded_at": d.created_at.isoformat() if d.created_at else None,
    }


async def record_consent(
    db: AsyncSession,
    student: Student,
    guardian_id: uuid.UUID | None,
    purpose: str,
    given: bool,
    method: str,
    note: str | None,
    actor_id: uuid.UUID | None,
) -> ConsentRecord:
    row = ConsentRecord(
        id=uuid7(),
        org_id=student.org_id,
        school_id=student.school_id,
        student_id=student.id,
        guardian_id=guardian_id,
        purpose=purpose,
        given=given,
        method=method,
        note=note,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    await audit(
        db,
        "people.consent." + ("given" if given else "withdrawn"),
        target_type="student",
        target_id=student.id,
        changes={"purpose": purpose, "method": method},
    )
    return row


async def consents(db: AsyncSession, student_id: uuid.UUID) -> dict[str, Any]:
    rows = (
        (
            await db.execute(
                select(ConsentRecord)
                .where(ConsentRecord.student_id == student_id)
                .order_by(ConsentRecord.created_at, ConsentRecord.id)
            )
        )
        .scalars()
        .all()
    )
    current: dict[str, Any] = {p: None for p in PURPOSES}
    for r in rows:
        current[r.purpose] = r.given
    return {
        "current": current,
        "history": [
            {
                "purpose": r.purpose,
                "given": r.given,
                "method": r.method,
                "guardian_id": str(r.guardian_id) if r.guardian_id else None,
                "at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }


async def has_consent(db: AsyncSession, student_id: uuid.UUID, purpose: str) -> bool:
    return bool((await consents(db, student_id))["current"].get(purpose))
