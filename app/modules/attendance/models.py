"""Attendance: a session is one register for a section on a day (period 0 for daily),
with one mark per pupil. Leave, staff days and punch machines sit beside it."""

import uuid
from datetime import date, datetime

from sqlalchemy import ForeignKey, SmallInteger, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, SchoolScoped, TimestampMixin

MARKS = ("P", "A", "L", "H", "LV", "OD")
"""present, absent, late, half day, approved leave, on duty"""


class AttendanceSession(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "attendance_session"
    __table_args__ = (UniqueConstraint("section_id", "on_date", "period"),)

    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"), index=True)
    section_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("section.id"))
    on_date: Mapped[date]
    period: Mapped[int] = mapped_column(SmallInteger, default=0)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("subject.id"), default=None)
    taken_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    taken_at: Mapped[datetime]
    version: Mapped[int] = mapped_column(default=1)
    # a voided register stays on record but counts nowhere
    voided_at: Mapped[datetime | None] = mapped_column(default=None)
    voided_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    void_reason: Mapped[str | None] = mapped_column(String(300), default=None)


class AttendanceMark(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "attendance_mark"
    __table_args__ = (UniqueConstraint("session_id", "student_id"),)

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("attendance_session.id", ondelete="CASCADE")
    )
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    mark: Mapped[str] = mapped_column(String(2))
    note: Mapped[str | None] = mapped_column(String(200), default=None)
    source: Mapped[str] = mapped_column(String(8), default="teacher")


class AbsenceEvent(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "absence_event"
    __table_args__ = (UniqueConstraint("student_id", "on_date"),)

    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"))
    on_date: Mapped[date]


class LeaveRequest(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "leave_request"

    student_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("student.id"), default=None)
    staff_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("staff_profile.id"), default=None)
    from_date: Mapped[date]
    to_date: Mapped[date]
    kind: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str] = mapped_column(String(500))
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("person_document.id"), default=None
    )
    status: Mapped[str] = mapped_column(String(10), default="pending")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    decided_at: Mapped[datetime | None] = mapped_column(default=None)
    decision_note: Mapped[str | None] = mapped_column(String(300), default=None)


class StaffDay(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "staff_day"
    __table_args__ = (UniqueConstraint("staff_id", "on_date"),)

    staff_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("staff_profile.id"))
    on_date: Mapped[date]
    first_in: Mapped[datetime | None] = mapped_column(default=None)
    last_out: Mapped[datetime | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(String(10))  # present, absent, half_day, leave, on_duty
    source: Mapped[str] = mapped_column(String(8))  # device, manual
    note: Mapped[str | None] = mapped_column(String(200), default=None)


class AttendanceDevice(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "attendance_device"

    serial: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    allowed_ip: Mapped[str | None] = mapped_column(String(45), default=None)
    marks_students: Mapped[bool] = mapped_column(default=False)
    active: Mapped[bool] = mapped_column(default=True)
    last_seen: Mapped[datetime | None] = mapped_column(default=None)
    last_stamp: Mapped[str | None] = mapped_column(String(20), default=None)
    # sha256 of the machine's own key; the key itself is shown once, when it is made
    key_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    refused_at: Mapped[datetime | None] = mapped_column(default=None)
    refused_ip: Mapped[str | None] = mapped_column(String(45), default=None)
    refused_count: Mapped[int] = mapped_column(default=0)


class DeviceUser(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "device_user"
    __table_args__ = (UniqueConstraint("school_id", "pin"),)

    pin: Mapped[str] = mapped_column(String(20))
    staff_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("staff_profile.id"), default=None)
    student_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("student.id"), default=None)


class DevicePunch(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "device_punch"
    __table_args__ = (UniqueConstraint("device_id", "pin", "punched_at"),)

    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("attendance_device.id"))
    pin: Mapped[str] = mapped_column(String(20))
    punched_at: Mapped[datetime]
    state: Mapped[str | None] = mapped_column(String(4), default=None)
    verify: Mapped[str | None] = mapped_column(String(4), default=None)
    raw: Mapped[str] = mapped_column(String(200))
    staff_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    student_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    # kept but not counted: "future" (far ahead of the server's clock) or "before_device"
    # (dated before the machine was added), both signs of a wrong clock on the machine
    flag: Mapped[str | None] = mapped_column(String(16), default=None)
