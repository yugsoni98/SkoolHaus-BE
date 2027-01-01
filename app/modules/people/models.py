"""Students, enrolments, guardians, staff, documents, consents and transfer certificates."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ForeignKey, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, SchoolScoped, TimestampMixin


class Student(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """One child in one school, for life. Codes follow the UDISE+ student form."""

    __tablename__ = "student"
    __table_args__ = (UniqueConstraint("school_id", "admission_number"),)

    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"), index=True)
    admission_number: Mapped[str] = mapped_column(String(40))
    admission_date: Mapped[date]
    # enrolled, left, passed_out
    status: Mapped[str] = mapped_column(String(12), default="enrolled")
    # PEN and APAAR ID are kept like Aadhaar: encrypted, the last four digits in the clear,
    # and a keyed index to find a pupil by the number (see gov_ids.py).
    pen_enc: Mapped[str | None] = mapped_column(Text, default=None)
    pen_index: Mapped[str | None] = mapped_column(String(64), default=None, index=True)
    pen_last4: Mapped[str | None] = mapped_column(String(4), default=None)
    apaar_enc: Mapped[str | None] = mapped_column(Text, default=None)
    apaar_index: Mapped[str | None] = mapped_column(String(64), default=None)
    apaar_last4: Mapped[str | None] = mapped_column(String(4), default=None)
    aadhaar_enc: Mapped[str | None] = mapped_column(Text, default=None)
    aadhaar_last4: Mapped[str | None] = mapped_column(String(4), default=None)
    name_as_aadhaar: Mapped[str | None] = mapped_column(String(150), default=None)
    mother_tongue: Mapped[str | None] = mapped_column(String(10), default=None)
    social_category: Mapped[str | None] = mapped_column(String(8), default=None)
    minority: Mapped[str | None] = mapped_column(String(12), default=None)
    bpl: Mapped[bool | None] = mapped_column(default=None)
    aay: Mapped[bool | None] = mapped_column(default=None)
    ews: Mapped[bool | None] = mapped_column(default=None)
    cwsn: Mapped[bool] = mapped_column(default=False)
    impairment_code: Mapped[int | None] = mapped_column(default=None)
    disability_percent: Mapped[int | None] = mapped_column(default=None)
    disability_certificate: Mapped[bool | None] = mapped_column(default=None)
    blood_group: Mapped[str | None] = mapped_column(String(4), default=None)
    indian_national: Mapped[bool] = mapped_column(default=True)
    out_of_school: Mapped[bool] = mapped_column(default=False)
    photo_file_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    search_text: Mapped[str] = mapped_column(Text, default="")
    custom: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    left_on: Mapped[date | None] = mapped_column(default=None)
    leaving_reason: Mapped[str | None] = mapped_column(String(200), default=None)
    # A legal hold (a court case, a police or board inquiry) stops any deletion of the
    # pupil's data while it stands.
    legal_hold_reason: Mapped[str | None] = mapped_column(String(300), default=None)
    legal_hold_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    legal_hold_at: Mapped[datetime | None] = mapped_column(default=None)
    # Set when a family's deletion request was carried out (see retention.py).
    erased_at: Mapped[datetime | None] = mapped_column(default=None)


class Enrolment(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "enrolment"
    __table_args__ = (UniqueConstraint("student_id", "year_id"),)

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("student.id", ondelete="CASCADE"), index=True
    )
    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"), index=True)
    class_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("school_class.id"), index=True)
    section_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("section.id"), index=True)
    roll_number: Mapped[int | None] = mapped_column(default=None)
    house_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("house.id"), default=None)
    stream_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("stream.id"), default=None)
    medium: Mapped[str | None] = mapped_column(String(8), default=None)
    rte: Mapped[bool] = mapped_column(default=False)
    previous_status: Mapped[str | None] = mapped_column(String(16), default=None)
    joined_on: Mapped[date]
    left_on: Mapped[date | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(String(12), default="active")
    result: Mapped[str | None] = mapped_column(String(16), default=None)
    marks_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), default=None)
    days_attended: Mapped[int | None] = mapped_column(default=None)
    board_reference: Mapped[str | None] = mapped_column(String(100), default=None)
    section_history: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))


class ElectiveChoice(IdMixin, TimestampMixin, SchoolScoped, Base):
    __tablename__ = "elective_choice"
    __table_args__ = (UniqueConstraint("enrolment_id", "class_subject_id"),)

    enrolment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("enrolment.id", ondelete="CASCADE"), index=True
    )
    class_subject_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("class_subject.id", ondelete="CASCADE")
    )


class Guardian(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    """A parent or guardian. Shared across the trust's schools, so siblings link up."""

    __tablename__ = "guardian"

    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"), index=True)
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_account.id"), default=None, unique=True
    )
    phones: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    email: Mapped[str | None] = mapped_column(String(254), default=None)
    occupation: Mapped[str | None] = mapped_column(String(100), default=None)
    education_level: Mapped[str | None] = mapped_column(String(24), default=None)
    income_band: Mapped[str | None] = mapped_column(String(24), default=None)
    address: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    erased_at: Mapped[datetime | None] = mapped_column(default=None)


class GuardianPhone(OrgScoped, Base):
    """Each of a guardian's phone numbers, kept by a database trigger from guardian.phones.

    Looking a number up in the JSON list can't use an index under row-level security (the
    JSON "contains" operator isn't leakproof, so the database checks every row of the
    table first), which made an import slower the more schools the server held. A plain
    text number here is found through its index."""

    __tablename__ = "guardian_phone"

    guardian_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("guardian.id", ondelete="CASCADE"), primary_key=True
    )
    phone: Mapped[str] = mapped_column(primary_key=True, index=True)


class StudentGuardian(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "student_guardian"
    __table_args__ = (UniqueConstraint("student_id", "guardian_id"),)

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("student.id", ondelete="CASCADE"), index=True
    )
    guardian_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("guardian.id", ondelete="CASCADE"), index=True
    )
    relation: Mapped[str] = mapped_column(String(16))
    is_primary: Mapped[bool] = mapped_column(default=False)
    can_collect: Mapped[bool] = mapped_column(default=True)
    gets_messages: Mapped[bool] = mapped_column(default=True)
    gets_fee_messages: Mapped[bool] = mapped_column(default=False)
    lives_with: Mapped[bool] = mapped_column(default=True)
    restriction: Mapped[str | None] = mapped_column(String(300), default=None)


class PersonDocument(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "person_document"

    subject_type: Mapped[str] = mapped_column(String(12))  # student, guardian, staff, application
    subject_id: Mapped[uuid.UUID] = mapped_column(index=True)
    kind: Mapped[str] = mapped_column(String(24))
    file_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("file_object.id"))
    status: Mapped[str] = mapped_column(String(12), default="received")
    verified_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    verified_at: Mapped[date | None] = mapped_column(default=None)
    note: Mapped[str | None] = mapped_column(String(300), default=None)


class ConsentRecord(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """Append-only: each change is a new row, so the history stays. A database trigger
    refuses updates and deletes; a deletion request may only clear the note and the proof."""

    __tablename__ = "consent_record"

    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    guardian_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("guardian.id"), default=None)
    purpose: Mapped[str] = mapped_column(String(24))
    given: Mapped[bool]
    method: Mapped[str] = mapped_column(String(12))  # paper, app, in_person
    note: Mapped[str | None] = mapped_column(String(300), default=None)
    # Paper consent needs proof: a scan of the signed form, or where the form is kept.
    proof_document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("person_document.id"), default=None
    )
    paper_kept_at: Mapped[str | None] = mapped_column(String(200), default=None)


class StaffProfile(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "staff_profile"
    __table_args__ = (UniqueConstraint("org_id", "employee_code"),)

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), unique=True)
    employee_code: Mapped[str] = mapped_column(String(40))
    designation: Mapped[str] = mapped_column(String(80))
    department: Mapped[str | None] = mapped_column(String(80), default=None)
    main_school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("school.id"), index=True)
    joined_on: Mapped[date]
    employment_type: Mapped[str] = mapped_column(String(16))
    qualifications: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    can_teach: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    status: Mapped[str] = mapped_column(String(12), default="active")  # active, leaving, left
    left_on: Mapped[date | None] = mapped_column(default=None)
    leaving_reason: Mapped[str | None] = mapped_column(String(200), default=None)


class StaffCheck(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "staff_check"

    staff_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff_profile.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(24))
    done_on: Mapped[date]
    valid_until: Mapped[date | None] = mapped_column(default=None)
    result: Mapped[str] = mapped_column(String(12))  # clear, concern, pending
    reference: Mapped[str | None] = mapped_column(String(100), default=None)
    file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("file_object.id"), default=None)
    note: Mapped[str | None] = mapped_column(String(300), default=None)


class TransferCertificate(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """Issued certificates never change. A correction cancels and reissues with a new serial;
    a lost one is reprinted as a numbered duplicate of the same serial."""

    __tablename__ = "transfer_certificate"
    __table_args__ = (UniqueConstraint("school_id", "serial_number", "copy"),)

    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    serial_number: Mapped[str] = mapped_column(String(40))
    copy: Mapped[int] = mapped_column(default=0)  # 0 is the original, 1.. are duplicates
    issued_on: Mapped[date]
    status: Mapped[str] = mapped_column(String(12), default="issued")  # issued, cancelled
    fields: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    dues_cleared_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    reissue_of: Mapped[uuid.UUID | None] = mapped_column(default=None)
    cancel_reason: Mapped[str | None] = mapped_column(String(300), default=None)


class DataRequest(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """A family's request about the data the school holds on a child: a copy of it, a
    correction, or deletion. The school answers each one by its due date and the answer
    stays on record."""

    __tablename__ = "data_request"

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("student.id", ondelete="CASCADE"), index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), index=True)
    kind: Mapped[str] = mapped_column(String(12))  # copy, correction, erasure
    detail: Mapped[str | None] = mapped_column(String(1000), default=None)
    status: Mapped[str] = mapped_column(String(10), default="open")  # open, done, refused
    due_on: Mapped[date]
    response: Mapped[str | None] = mapped_column(String(1000), default=None)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    decided_at: Mapped[datetime | None] = mapped_column(default=None)
    copy_file_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    # A deletion request: the plan one person made, which a second person approves.
    erasure_plan: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    planned_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    planned_at: Mapped[datetime | None] = mapped_column(default=None)


class GuardianMatchFlag(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """An import or admission found a guardian on record with the same phone but another
    name or relation. A new guardian was made instead of linking the child to a stranger;
    staff confirm they are different people or merge the two."""

    __tablename__ = "guardian_match_flag"

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("student.id", ondelete="CASCADE"), index=True
    )
    guardian_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("guardian.id", ondelete="CASCADE"), index=True
    )  # the one just made
    other_guardian_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("guardian.id", ondelete="CASCADE"), index=True
    )  # the one already on record
    reason: Mapped[str] = mapped_column(String(24))  # other_name, other_relation
    source: Mapped[str] = mapped_column(String(12))  # import, admission
    status: Mapped[str] = mapped_column(String(10), default="open")  # open, separate, merged
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    resolved_at: Mapped[datetime | None] = mapped_column(default=None)
