"""Admission cycles, seat plans, enquiries, applications and seat draws."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, SchoolScoped, TimestampMixin


class AdmissionCycle(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "admission_cycle"

    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    opens_on: Mapped[date]
    closes_on: Mapped[date]
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft, open, closed
    required_documents: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))


class SeatPlan(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "seat_plan"
    __table_args__ = (UniqueConstraint("cycle_id", "grade_level"),)

    cycle_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admission_cycle.id", ondelete="CASCADE"), index=True
    )
    grade_level: Mapped[str] = mapped_column(String(8))
    total_seats: Mapped[int] = mapped_column(Integer)
    rte_seats: Mapped[int] = mapped_column(Integer, default=0)
    rte_reason: Mapped[str | None] = mapped_column(String(300), default=None)
    quotas: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class Enquiry(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "enquiry"

    cycle_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admission_cycle.id", ondelete="CASCADE"), index=True
    )
    child_name: Mapped[str] = mapped_column(String(150))
    birth_date: Mapped[date | None] = mapped_column(default=None)
    grade_level: Mapped[str] = mapped_column(String(8))
    guardian_name: Mapped[str] = mapped_column(String(150))
    phone: Mapped[str] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(254), default=None)
    source: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(12), default="new")
    follow_up_on: Mapped[date | None] = mapped_column(default=None)
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(default=None)
    note: Mapped[str | None] = mapped_column(String(500), default=None)
    application_id: Mapped[uuid.UUID | None] = mapped_column(default=None)


class Application(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "application"
    __table_args__ = (UniqueConstraint("school_id", "application_number"),)

    cycle_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admission_cycle.id", ondelete="CASCADE"), index=True
    )
    application_number: Mapped[str] = mapped_column(String(40))
    grade_level: Mapped[str] = mapped_column(String(8))
    pool: Mapped[str] = mapped_column(String(8), default="general")  # general, rte
    child: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    guardians: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    phone: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(16), default="submitted")
    defect_note: Mapped[str | None] = mapped_column(String(500), default=None)
    defect_due: Mapped[date | None] = mapped_column(default=None)
    reject_reason: Mapped[str | None] = mapped_column(String(500), default=None)
    age_years: Mapped[int | None] = mapped_column(default=None)
    age_months: Mapped[int | None] = mapped_column(default=None)
    age_ok: Mapped[bool] = mapped_column(default=True)
    age_override_reason: Mapped[str | None] = mapped_column(String(300), default=None)
    priority: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    assessment: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    source: Mapped[str] = mapped_column(String(12), default="staff")  # staff, public
    student_id: Mapped[uuid.UUID | None] = mapped_column(default=None)  # unique when set
    offered_at: Mapped[datetime | None] = mapped_column(default=None)


class ApplicationEvent(IdMixin, TimestampMixin, SchoolScoped, Base):
    __tablename__ = "application_event"

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("application.id", ondelete="CASCADE"), index=True
    )
    from_status: Mapped[str | None] = mapped_column(String(16), default=None)
    to_status: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(String(500), default=None)
    by: Mapped[uuid.UUID | None] = mapped_column(default=None)


class SeatDraw(IdMixin, TimestampMixin, SchoolScoped, Base):
    __tablename__ = "seat_draw"
    __table_args__ = (UniqueConstraint("cycle_id", "grade_level", "pool"),)

    cycle_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admission_cycle.id", ondelete="CASCADE"), index=True
    )
    grade_level: Mapped[str] = mapped_column(String(8))
    pool: Mapped[str] = mapped_column(String(8))
    seed: Mapped[str] = mapped_column(String(64))
    method_version: Mapped[int] = mapped_column(Integer, default=1)
    entrants: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    result: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    result_hash: Mapped[str] = mapped_column(String(64))
    ran_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
