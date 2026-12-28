"""Academic structure: years, terms, calendar, classes, sections, subjects, teachers."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import ForeignKey, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, SchoolScoped, TimestampMixin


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


_ = (Any, text)  # kept for the models added in later steps
