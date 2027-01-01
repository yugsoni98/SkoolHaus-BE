"""What a family's deletion request removes and what the school must keep: the one place the
retention rules live. docs/retention.md explains each rule for the school; a test checks that
every rule here is written up there.

A deletion request goes in three steps. Staff with people.privacy.manage make the plan: what
goes, what stays and why, and anything that stops it. A second person with the same
permission reads the plan and approves it; only then does the system erase. Each step is
audited, and the audit row holds counts, never the erased values.

Erasure refuses while the pupil is still on the roll, while fees are still due or money is
still moving (a cheque clearing, a refund, an AutoPay mandate, an open online payment), while a
transfer certificate waits to be reissued, and while a legal hold stands on the pupil."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events.handlers import on
from app.core.events.outbox import emit
from app.core.files import storage
from app.core.files.models import FileObject
from app.modules.identity.models import (
    Credential,
    LoginIdentity,
    MfaRecoveryCode,
    Person,
    UserAccount,
)
from app.modules.people.models import (
    ConsentRecord,
    DataRequest,
    Guardian,
    GuardianMatchFlag,
    PersonDocument,
    Student,
    StudentGuardian,
    TransferCertificate,
)
from app.modules.people.students import full_name, search_text

FILES_ERASED = "people.files.erased"
ERASED_TEXT = "[erased]"


@dataclass(frozen=True)
class Rule:
    key: str
    action: str  # erase: removed or blanked; keep: kept as it is; minimal: kept, reduced
    what: str
    why: str


RULES: tuple[Rule, ...] = (
    # What goes ---------------------------------------------------------------------------
    Rule(
        "identity_numbers",
        "erase",
        "Aadhaar number (stored encrypted) and its last four digits, name as on Aadhaar, APAAR ID",
        "No law asks a school to keep them once the pupil has left; APAAR rests on consent.",
    ),
    Rule(
        "health",
        "erase",
        "Blood group, type and percentage of disability, disability certificate flag",
        "Health data is kept only while the school looks after the child.",
    ),
    Rule(
        "family_means",
        "erase",
        "BPL, AAY and EWS flags",
        "Needed only for schemes while the pupil studies here.",
    ),
    Rule(
        "custom_fields",
        "erase",
        "The school's own extra fields on the pupil",
        "Not part of any register the law asks for.",
    ),
    Rule(
        "documents",
        "erase",
        "Uploaded documents and photo of the pupil, the guardians and the admission form "
        "(birth certificate, Aadhaar copy, certificates, scans of consent forms)",
        "The facts the registers need are already written on the record; the files are not.",
    ),
    Rule(
        "guardian_contact",
        "erase",
        "Guardians' phones, e-mail, address, occupation, education, income band and date of "
        "birth, for guardians with no other child at the school or trust",
        "Contact details are kept only to reach the family while the child studies here.",
    ),
    Rule(
        "accounts",
        "erase",
        "The pupil's and parents' sign-in accounts: phone and e-mail logins, passwords, "
        "authenticator codes, devices for app alerts; the accounts are closed",
        "There is nothing left to sign in to.",
    ),
    Rule(
        "messages",
        "erase",
        "Text, variables and phone or e-mail of messages sent about the pupil or to the "
        "erased guardians (the count of messages stays for billing)",
        "The message log is for delivery, not a record the school must keep.",
    ),
    Rule(
        "notes",
        "erase",
        "Free-text notes: attendance notes, leave reasons and their documents, marks and "
        "result remarks, progress-card notes, custody restrictions, consent notes",
        "Notes can hold health and family details; the marks and answers they sit on stay.",
    ),
    Rule(
        "admission_form",
        "erase",
        "The admission form's child and guardian details, the enquiry's contact details, "
        "the admission history notes",
        "The admission register entry below keeps what the law asks for.",
    ),
    Rule(
        "device_ids",
        "erase",
        "Punch machine user IDs and guardian match flags",
        "Only used while the pupil attends.",
    ),
    # What stays --------------------------------------------------------------------------
    Rule(
        "admission_register",
        "minimal",
        "Name, date of birth, gender, admission number and date, leaving date and reason, "
        "each year's class, section, result and days attended, parents' names and relation",
        "The admission and withdrawal register is kept for good under the state's education "
        "rules and the RTE Act; a transfer certificate is issued from it.",
    ),
    Rule(
        "transfer_certificates",
        "keep",
        "Issued transfer certificates and what was printed on them",
        "Duplicates and board or court checks are answered from the school's TC record.",
    ),
    Rule(
        "fee_accounts",
        "keep",
        "Invoices, receipts with the payer's name, payments, refunds, concessions, "
        "online-payment records and the ledger",
        "Books of account are kept at least 8 years under the Income-tax Act (section 44AA, "
        "rule 6F) and the trust's own audit.",
    ),
    Rule(
        "udise_figures",
        "minimal",
        "PEN, social category, minority group, CWSN yes or no, mother tongue, RTE seat",
        "These are the figures already reported in UDISE+; PEN links the record to it.",
    ),
    Rule(
        "attendance_marks",
        "keep",
        "Each day's present or absent mark, without notes",
        "Days attended go on the register, the TC and the UDISE+ return.",
    ),
    Rule(
        "exam_results",
        "minimal",
        "Marks and published results, without remarks",
        "The result register and board records are kept by the school.",
    ),
    Rule(
        "consent_history",
        "minimal",
        "Each consent given or withdrawn, by whom and when, without notes or scans",
        "Proof of consent and of its withdrawal, as the DPDP Act asks the school to show.",
    ),
    Rule(
        "data_requests",
        "keep",
        "This request and the family's earlier ones, with the answers",
        "Proof that the request was answered, and how.",
    ),
    Rule(
        "audit_log",
        "keep",
        "The audit log",
        "The security record of who did what; it never holds the values of sensitive fields.",
    ),
)
BY_KEY = {r.key: r for r in RULES}

_STUDENT_CLEARED = {
    "identity_numbers": ("aadhaar_enc", "aadhaar_last4", "name_as_aadhaar", "apaar_enc"),
    "health": ("blood_group", "impairment_code", "disability_percent", "disability_certificate"),
    "family_means": ("bpl", "aay", "ews"),
}
# Cleared with a field, not counted apart: the APAAR ID's index and last four digits.
_CLEARED_WITH = {"apaar_enc": ("apaar_index", "apaar_last4")}
_GUARDIAN_CLEARED = ("phones", "email", "occupation", "education_level", "income_band", "address")


# Blockers ---------------------------------------------------------------------------------


async def blockers(db: AsyncSession, student: Student) -> list[dict[str, Any]]:
    """What stops the erasure now, each with a code and a sentence for the screen."""
    from app.modules.people import leaving

    out: list[dict[str, Any]] = []

    def add(code: str, message: str, **details: Any) -> None:
        out.append({"code": code, "message": message, **details})

    if student.erased_at is not None:
        add("already_erased", "This pupil's data has already been erased.")
    if student.legal_hold_reason:
        add("legal_hold", f"A legal hold stands on this pupil: {student.legal_hold_reason}")
    if student.status == "enrolled":
        add(
            "still_enrolled",
            "The pupil is still on the roll. Record their leaving first; the school needs "
            "the family's details while it teaches the child.",
        )
    cancelled = (
        await db.execute(
            select(func.count()).where(
                TransferCertificate.student_id == student.id,
                TransferCertificate.status == "cancelled",
                TransferCertificate.copy == 0,
            )
        )
    ).scalar_one()
    live = (
        await db.execute(
            select(func.count()).where(
                TransferCertificate.student_id == student.id,
                TransferCertificate.status == "issued",
                TransferCertificate.copy == 0,
            )
        )
    ).scalar_one()
    if cancelled and not live:
        add(
            "open_transfer",
            "A transfer certificate was cancelled and not reissued yet. Finish the transfer first.",
        )
    dues = 0
    for check in leaving.DUES_CHECKS:
        found = await check(db, student)
        dues += found or 0
    if dues > 0:
        add("open_dues", "Fees are still due. Collect or waive them first.", amount=dues)
    moving = await _money_moving(db, student)
    if moving:
        add("money_moving", "Money is still moving: " + ", ".join(moving) + ".")
    return out


async def _money_moving(db: AsyncSession, student: Student) -> list[str]:
    from app.modules.fees.models import FeeMandate, FeeRefund, GatewayOrder, Payment

    found: list[str] = []
    if (
        await db.execute(
            select(Payment.id)
            .where(Payment.student_id == student.id, Payment.status == "pending")
            .limit(1)
        )
    ).first():
        found.append("a cheque or payment is still clearing")
    if (
        await db.execute(
            select(FeeRefund.id)
            .join(Payment, Payment.id == FeeRefund.payment_id)
            .where(Payment.student_id == student.id, FeeRefund.status == "pending")
            .limit(1)
        )
    ).first():
        found.append("a refund is pending")
    if (
        await db.execute(
            select(FeeMandate.id)
            .where(
                FeeMandate.student_id == student.id, FeeMandate.status.in_(("pending", "active"))
            )
            .limit(1)
        )
    ).first():
        found.append("a UPI AutoPay mandate is on")
    if (
        await db.execute(
            select(GatewayOrder.id)
            .where(
                GatewayOrder.student_id == student.id,
                GatewayOrder.status == "created",
                GatewayOrder.expires_at > datetime.now(UTC),
            )
            .limit(1)
        )
    ).first():
        found.append("an online payment is open")
    return found


# The plan ---------------------------------------------------------------------------------


@dataclass
class _Scope:
    """Everything the erasure touches, found once for the plan and again for the run."""

    student: Student
    person: Person
    guardians: list[tuple[StudentGuardian, Guardian, Person, bool]]  # bool: erase it
    accounts: list[UserAccount]
    documents: list[PersonDocument]
    application_ids: list[uuid.UUID]


async def _scope(db: AsyncSession, student: Student) -> _Scope:
    from app.modules.admissions.models import Application

    person = await db.get(Person, student.person_id)
    assert person is not None
    links = (
        await db.execute(
            select(StudentGuardian, Guardian, Person)
            .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
            .join(Person, Person.id == Guardian.person_id)
            .where(StudentGuardian.student_id == student.id)
            .order_by(StudentGuardian.created_at)
        )
    ).all()
    guardians = []
    for link, g, p in links:
        others = (
            await db.execute(
                select(func.count())
                .select_from(StudentGuardian)
                .join(Student, Student.id == StudentGuardian.student_id)
                .where(
                    StudentGuardian.guardian_id == g.id,
                    StudentGuardian.student_id != student.id,
                    Student.erased_at.is_(None),
                )
            )
        ).scalar_one()
        guardians.append((link, g, p, others == 0))
    # Sign-in accounts that close: the pupil's own, and erased guardians' parent accounts.
    # A staff member who is also a parent keeps their staff account.
    ids = [g.account_id for _l, g, _p, erase in guardians if erase and g.account_id]
    accounts = list(
        (
            await db.execute(
                select(UserAccount).where(
                    or_(
                        UserAccount.person_id == student.person_id,
                        UserAccount.id.in_(ids),
                    ),
                    UserAccount.kind.in_(("student", "guardian")),
                )
            )
        ).scalars()
    )
    apps = [
        a
        for (a,) in (
            await db.execute(select(Application.id).where(Application.student_id == student.id))
        ).all()
    ]
    subjects = [("student", student.id)] + [
        ("guardian", g.id) for _l, g, _p, erase in guardians if erase
    ]
    subjects += [("application", a) for a in apps]
    docs = list(
        (
            await db.execute(
                select(PersonDocument).where(
                    or_(
                        *[
                            (PersonDocument.subject_type == t) & (PersonDocument.subject_id == i)
                            for t, i in subjects
                        ]
                    )
                )
            )
        ).scalars()
    )
    return _Scope(student, person, guardians, accounts, docs, apps)


async def _counts(db: AsyncSession, sc: _Scope) -> dict[str, int]:
    """How many records each rule touches, for the plan."""
    from app.modules.attendance.models import AttendanceMark, LeaveRequest
    from app.modules.comms.models import Message
    from app.modules.exams.models import ExamResult, MarkEntry
    from app.modules.fees.models import Invoice, Payment

    s = sc.student

    async def n(stmt: Any) -> int:
        return int((await db.execute(stmt)).scalar_one())

    guardian_ids = [g.id for _l, g, _p, erase in sc.guardians if erase]
    account_ids = [a.id for a in sc.accounts]
    filled = {
        key: sum(1 for c in cols if getattr(s, c) not in (None, False))
        for key, cols in _STUDENT_CLEARED.items()
    }
    return {
        **filled,
        "custom_fields": len(s.custom or {}),
        "documents": len(sc.documents)
        + await n(
            select(func.count()).where(
                DataRequest.student_id == s.id, DataRequest.copy_file_id.is_not(None)
            )
        ),
        "guardian_contact": len(guardian_ids),
        "accounts": len(account_ids),
        "messages": await n(
            select(func.count()).where(
                or_(
                    Message.student_id == s.id,
                    Message.guardian_id.in_(guardian_ids),
                    Message.account_id.in_(account_ids),
                )
            )
        ),
        "notes": await n(
            select(func.count()).where(
                AttendanceMark.student_id == s.id, AttendanceMark.note.is_not(None)
            )
        )
        + await n(select(func.count()).where(LeaveRequest.student_id == s.id))
        + await n(
            select(func.count()).where(MarkEntry.student_id == s.id, MarkEntry.remark.is_not(None))
        )
        + await n(
            select(func.count()).where(
                ExamResult.student_id == s.id, ExamResult.remark.is_not(None)
            )
        )
        + await n(
            select(func.count()).where(
                ConsentRecord.student_id == s.id,
                or_(
                    ConsentRecord.note.is_not(None),
                    ConsentRecord.paper_kept_at.is_not(None),
                    ConsentRecord.proof_document_id.is_not(None),
                ),
            )
        )
        + sum(1 for link, _g, _p, _e in sc.guardians if link.restriction),
        "admission_form": len(sc.application_ids),
        "admission_register": 1,
        "transfer_certificates": await n(
            select(func.count()).where(TransferCertificate.student_id == s.id)
        ),
        "fee_accounts": await n(select(func.count()).where(Invoice.student_id == s.id))
        + await n(select(func.count()).where(Payment.student_id == s.id)),
        "udise_figures": 1,
        "attendance_marks": await n(select(func.count()).where(AttendanceMark.student_id == s.id)),
        "exam_results": await n(select(func.count()).where(MarkEntry.student_id == s.id))
        + await n(select(func.count()).where(ExamResult.student_id == s.id)),
        "consent_history": await n(select(func.count()).where(ConsentRecord.student_id == s.id)),
        "data_requests": await n(select(func.count()).where(DataRequest.student_id == s.id)),
        "audit_log": 1,
    }


def _fingerprint(plan: dict[str, Any]) -> str:
    """Stands for the plan's content, so approval runs exactly what was shown."""
    body = {k: plan[k] for k in ("student", "erase", "keep", "guardians", "accounts")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


async def build_plan(db: AsyncSession, student: Student) -> dict[str, Any]:
    sc = await _scope(db, student)
    counts = await _counts(db, sc)
    plan: dict[str, Any] = {
        "student": {
            "id": str(student.id),
            "name": full_name(sc.person),
            "admission_number": student.admission_number,
        },
        "erase": [
            {"rule": r.key, "what": r.what, "why": r.why, "count": counts.get(r.key, 0)}
            for r in RULES
            if r.action == "erase"
        ],
        "keep": [
            {
                "rule": r.key,
                "what": r.what,
                "why": r.why,
                "minimal": r.action == "minimal",
                "count": counts.get(r.key, 0),
            }
            for r in RULES
            if r.action != "erase"
        ],
        "guardians": [
            {
                "id": str(g.id),
                "name": full_name(p),
                "relation": link.relation,
                "action": "erase" if erase else "keep",
                "why": (
                    "No other child here: contact details go, the name stays on the register."
                    if erase
                    else "Also the guardian of another child here: their details stay."
                ),
            }
            for link, g, p, erase in sc.guardians
        ],
        "accounts": len(sc.accounts),
        "blockers": await blockers(db, student),
    }
    plan["fingerprint"] = _fingerprint(plan)
    plan["made_at"] = datetime.now(UTC).isoformat()
    return plan


# The run ----------------------------------------------------------------------------------


def _rows(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


async def erase(db: AsyncSession, student: Student, actor_id: uuid.UUID) -> dict[str, int]:
    """Carry out the plan for one pupil, in the caller's transaction. Returns what was done,
    by rule. Stored files are removed after commit, through the outbox."""
    from app.modules.admissions.models import Application, ApplicationEvent, Enquiry
    from app.modules.attendance.models import AttendanceMark, DeviceUser, LeaveRequest
    from app.modules.comms.models import Message, PushDevice
    from app.modules.exams.models import ExamResult, HpcEntry, MarkEntry
    from app.modules.identity.sessions import revoke_all_for_account

    sc = await _scope(db, student)
    s, now = student, datetime.now(UTC)
    done: dict[str, int] = {}

    # The pupil's own record: identity numbers, health, means, extra fields, photo.
    for key, cols in _STUDENT_CLEARED.items():
        done[key] = sum(1 for c in cols if getattr(s, c) not in (None, False))
        for c in cols:
            setattr(s, c, None)
            for also in _CLEARED_WITH.get(c, ()):
                setattr(s, also, None)
    done["custom_fields"] = len(s.custom or {})
    s.custom = {}
    s.photo_file_id = None
    s.erased_at, s.updated_by = now, actor_id
    s.search_text = search_text(sc.person, s)

    # Guardians with no other child: contact details go, the name stays for the register.
    erased_guardians = [g for _l, g, _p, erase in sc.guardians if erase]
    for _link, g, p, erase in sc.guardians:
        if not erase:
            continue
        g.phones, g.email, g.occupation, g.education_level, g.income_band = (
            [],
            None,
            None,
            None,
            None,
        )
        g.address, g.erased_at, g.updated_by = {}, now, actor_id
        p.birth_date, p.updated_by = None, actor_id
    done["guardian_contact"] = len(erased_guardians)
    await db.execute(
        update(StudentGuardian)
        .where(StudentGuardian.student_id == s.id)
        .values(restriction=None, updated_by=actor_id)
    )

    # Accounts close; every way to sign in to them goes.
    account_ids = [a.id for a in sc.accounts]
    for a in sc.accounts:
        a.status, a.updated_by = "disabled", actor_id
        await revoke_all_for_account(db, a.id, "data_erased")
    if account_ids:
        for model in (LoginIdentity, Credential, MfaRecoveryCode, PushDevice):
            await db.execute(delete(model).where(model.account_id.in_(account_ids)))
        await db.execute(
            update(Guardian)
            .where(Guardian.account_id.in_(account_ids))
            .values(account_id=None, updated_by=actor_id)
        )
    done["accounts"] = len(account_ids)

    # Messages keep their count, channel and status; the text and address go.
    guardian_ids = [g.id for g in erased_guardians]
    done["messages"] = _rows(
        await db.execute(
            update(Message)
            .where(
                or_(
                    Message.student_id == s.id,
                    Message.guardian_id.in_(guardian_ids),
                    Message.account_id.in_(account_ids),
                )
            )
            .values(body=ERASED_TEXT, variables={}, address=None)
        )
    )

    # Free-text notes. Consent rows may only lose their note and proof (a database rule).
    notes = 0
    for stmt in (
        update(AttendanceMark)
        .where(AttendanceMark.student_id == s.id, AttendanceMark.note.is_not(None))
        .values(note=None),
        update(LeaveRequest)
        .where(LeaveRequest.student_id == s.id)
        .values(reason=ERASED_TEXT, decision_note=None, document_id=None),
        update(MarkEntry)
        .where(MarkEntry.student_id == s.id, MarkEntry.remark.is_not(None))
        .values(remark=None),
        update(ExamResult)
        .where(ExamResult.student_id == s.id, ExamResult.remark.is_not(None))
        .values(remark=None),
        update(HpcEntry)
        .where(HpcEntry.student_id == s.id, HpcEntry.note.is_not(None))
        .values(note=None),
        update(ConsentRecord)
        .where(
            ConsentRecord.student_id == s.id,
            or_(
                ConsentRecord.note.is_not(None),
                ConsentRecord.paper_kept_at.is_not(None),
                ConsentRecord.proof_document_id.is_not(None),
            ),
        )
        .values(note=None, paper_kept_at=None, proof_document_id=None),
    ):
        notes += _rows(await db.execute(stmt))
    done["notes"] = notes

    # The admission form and the enquiry it came from.
    if sc.application_ids:
        await db.execute(
            update(Application)
            .where(Application.id.in_(sc.application_ids))
            .values(
                child={"erased": True},
                guardians=[],
                phone="",
                priority={},
                assessment=None,
                defect_note=None,
                reject_reason=None,
                age_override_reason=None,
            )
        )
        await db.execute(
            update(Enquiry)
            .where(Enquiry.application_id.in_(sc.application_ids))
            .values(
                child_name=ERASED_TEXT, guardian_name=ERASED_TEXT, phone="", email=None, note=None
            )
        )
        await db.execute(
            update(ApplicationEvent)
            .where(ApplicationEvent.application_id.in_(sc.application_ids))
            .values(note=None)
        )
    done["admission_form"] = len(sc.application_ids)

    done["device_ids"] = _rows(
        await db.execute(delete(DeviceUser).where(DeviceUser.student_id == s.id))
    ) + _rows(
        await db.execute(delete(GuardianMatchFlag).where(GuardianMatchFlag.student_id == s.id))
    )

    # Documents and earlier data copies: rows now, stored bytes after commit.
    file_ids = [d.file_id for d in sc.documents]
    copies = await db.execute(
        update(DataRequest)
        .where(DataRequest.student_id == s.id, DataRequest.copy_file_id.is_not(None))
        .values(copy_file_id=None)
        .returning(DataRequest.copy_file_id)
    )
    file_ids += [f for (f,) in copies.all() if f]
    keys: list[str] = []
    if sc.documents:
        await db.execute(
            delete(PersonDocument).where(PersonDocument.id.in_([d.id for d in sc.documents]))
        )
    if file_ids:
        files = list(
            (await db.execute(select(FileObject).where(FileObject.id.in_(file_ids)))).scalars()
        )
        keys = [f.storage_key for f in files]
        await db.execute(delete(FileObject).where(FileObject.id.in_([f.id for f in files])))
    done["documents"] = len(file_ids)
    await db.flush()
    if keys:
        await emit(db, FILES_ERASED, {"keys": keys})
    return done


@on(FILES_ERASED, queue="documents")
async def remove_files(_db: AsyncSession, payload: dict[str, Any]) -> None:
    """After the erasure commits, the stored files themselves go."""
    await storage.delete_keys([str(k) for k in payload.get("keys", [])])
