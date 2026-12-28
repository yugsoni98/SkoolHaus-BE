"""Academic structure: years, terms, calendar, classes, sections, subjects, teachers."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import ForeignKey, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, SchoolScoped, TimestampMixin


class AcademicYear(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "academic_year"
    __table_args__ = (UniqueConstraint("school_id", "name"),)

    name: Mapped[str] = mapped_column(String(20))
    start_date: Mapped[date]
    end_date: Mapped[date]
    status: Mapped[str] = mapped_column(String(12), default="planning")  # planning, active, closed
    board: Mapped[str | None] = mapped_column(String(16), default=None)


class AcademicTerm(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "academic_term"

    year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_year.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[dict[str, str]]
    kind: Mapped[str] = mapped_column(String(12), default="term")  # term, semester, quarter
    position: Mapped[int] = mapped_column(default=1)
    start_date: Mapped[date]
    end_date: Mapped[date]


class CalendarEntry(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "calendar_entry"

    year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_year.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[dict[str, str]]
    start_date: Mapped[date]
    end_date: Mapped[date]
    class_ids: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    section_ids: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    repeats_yearly: Mapped[bool] = mapped_column(default=False)
    note: Mapped[str | None] = mapped_column(String(300), default=None)


class Stream(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "stream"
    __table_args__ = (UniqueConstraint("school_id", "code"),)

    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[dict[str, str]]
    status: Mapped[str] = mapped_column(String(12), default="active")


class House(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "house"

    name: Mapped[dict[str, str]]
    colour: Mapped[str | None] = mapped_column(String(7), default=None)
    status: Mapped[str] = mapped_column(String(12), default="active")


class SchoolClass(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "school_class"
    __table_args__ = (UniqueConstraint("year_id", "grade_level", "board"),)

    year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_year.id", ondelete="CASCADE"), index=True
    )
    grade_level: Mapped[str] = mapped_column(ForeignKey("grade_level.code"))
    name: Mapped[dict[str, str]]
    board: Mapped[str] = mapped_column(String(16), default="")
    position: Mapped[int]
    status: Mapped[str] = mapped_column(String(12), default="open")


class Section(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "section"
    __table_args__ = (UniqueConstraint("class_id", "name"),)

    year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_year.id", ondelete="CASCADE"), index=True
    )
    class_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("school_class.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(20))
    display_name: Mapped[dict[str, str]]
    normal_limit: Mapped[int]
    hard_limit: Mapped[int]
    stream_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("stream.id"), default=None)
    medium: Mapped[str | None] = mapped_column(String(8), default=None)
    room: Mapped[str | None] = mapped_column(String(40), default=None)
    status: Mapped[str] = mapped_column(String(12), default="open")
    custom: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class Subject(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "subject"

    school_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    code: Mapped[str] = mapped_column(String(20))
    board_code: Mapped[str | None] = mapped_column(String(20), default=None)
    name: Mapped[dict[str, str]]
    kind: Mapped[str] = mapped_column(String(16))  # scholastic, language, co_scholastic, ...
    language_code: Mapped[str | None] = mapped_column(ForeignKey("language.code"), default=None)
    indian_language: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(12), default="active")


class SubjectGroup(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "subject_group"
    __table_args__ = (UniqueConstraint("class_id", "key"),)

    class_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("school_class.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(40))
    name: Mapped[dict[str, str]]
    min_choose: Mapped[int]
    max_choose: Mapped[int]
    weight_hint: Mapped[dict[str, Any] | None] = mapped_column(default=None)


class ClassSubject(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "class_subject"
    __table_args__ = (UniqueConstraint("class_id", "subject_id"),)

    class_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("school_class.id", ondelete="CASCADE"), index=True
    )
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subject.id"))
    requirement: Mapped[str] = mapped_column(String(12))  # compulsory, elective
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("subject_group.id", ondelete="CASCADE"), default=None
    )
    language_slot: Mapped[str | None] = mapped_column(String(4), default=None)
    periods_per_week: Mapped[int] = mapped_column(default=0)
    assessed: Mapped[str] = mapped_column(String(8), default="marks")  # marks, grades, none
    section_ids: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    stream_ids: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))


class TeachingAssignment(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "teaching_assignment"

    year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_year.id", ondelete="CASCADE"), index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"))
    section_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("section.id", ondelete="CASCADE"), index=True
    )
    subject_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("subject.id"), default=None)
    kind: Mapped[str] = mapped_column(String(16))  # class_teacher, subject_teacher, co_teacher
    valid_from: Mapped[date]
    valid_until: Mapped[date | None] = mapped_column(default=None)


class PromotionMap(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "promotion_map"
    __table_args__ = (UniqueConstraint("to_year_id", "from_class_id"),)

    from_year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_year.id", ondelete="CASCADE")
    )
    to_year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_year.id", ondelete="CASCADE"), index=True
    )
    from_class_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("school_class.id", ondelete="CASCADE")
    )
    to_class_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("school_class.id", ondelete="CASCADE"), default=None
    )
    leaves: Mapped[bool] = mapped_column(default=False)
