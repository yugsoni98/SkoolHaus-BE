"""A weekly timetable per academic year: bell schedules, rooms, slots and the day's
substitutions. Days are 0 for Monday to 6 for Sunday; periods count from 1."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import ForeignKey, SmallInteger, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, SchoolScoped, TimestampMixin


class BellSchedule(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "bell_schedule"

    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    days: Mapped[list[Any]]
    periods: Mapped[list[Any]]  # [{"n": 1, "start": "08:00", "end": "08:40"}, {"break": ...}]
    is_default: Mapped[bool] = mapped_column(default=False)
    # days that run on a shorter list of periods, such as a Saturday half day
    half_days: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"), default=list)
    half_day_periods: Mapped[list[Any]] = mapped_column(
        server_default=text("'[]'::jsonb"), default=list
    )


class Room(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "room"
    __table_args__ = (UniqueConstraint("school_id", "code"),)

    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(12))
    capacity: Mapped[int | None] = mapped_column(default=None)
    active: Mapped[bool] = mapped_column(default=True)


class Timetable(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "timetable"

    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    bell_schedule_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bell_schedule.id"))
    status: Mapped[str] = mapped_column(String(10), default="draft")
    generated_at: Mapped[datetime | None] = mapped_column(default=None)
    unplaced: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    published_at: Mapped[datetime | None] = mapped_column(default=None)
    # a draft copy of a published timetable, where changes wait until it is published
    based_on_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("timetable.id", ondelete="SET NULL"), default=None
    )


class TimetableSlot(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "timetable_slot"
    __table_args__ = (
        UniqueConstraint("timetable_id", "section_id", "day", "period", "subject_id"),
    )

    timetable_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("timetable.id", ondelete="CASCADE"), index=True
    )
    section_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("section.id"))
    day: Mapped[int] = mapped_column(SmallInteger)
    period: Mapped[int] = mapped_column(SmallInteger)
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subject.id"))
    group_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    teacher_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_account.id"), default=None
    )
    room_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("room.id"), default=None)
    locked: Mapped[bool] = mapped_column(default=False)


class Substitution(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "substitution"
    __table_args__ = (
        UniqueConstraint("on_date", "section_id", "period"),
        UniqueConstraint("on_date", "substitute_id", "period"),
    )

    on_date: Mapped[date]
    section_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("section.id"))
    period: Mapped[int] = mapped_column(SmallInteger)
    slot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("timetable_slot.id", ondelete="SET NULL"), default=None
    )
    absent_teacher_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_account.id"), default=None
    )
    substitute_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"))
    reason: Mapped[str | None] = mapped_column(String(200), default=None)
