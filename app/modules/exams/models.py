"""Assessment: grade scales, a plan per class with components and weights, a marks sheet
per component, section and subject, results worked out from approved sheets, and the
holistic progress card inputs."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ForeignKey, Numeric, SmallInteger, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, SchoolScoped, TimestampMixin


class GradeScale(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "grade_scale"

    school_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    name: Mapped[str] = mapped_column(String(60))
    bands: Mapped[list[Any]]  # [{"grade": "A1", "from": 91, "to": 100, "remark": "..."}]


class AssessmentPlan(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "assessment_plan"
    __table_args__ = (UniqueConstraint("year_id", "class_id", "name"),)

    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"), index=True)
    class_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("school_class.id"))
    name: Mapped[str] = mapped_column(String(80))
    scale_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("grade_scale.id"))
    pass_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal(33))
    pass_each_kind: Mapped[bool] = mapped_column(default=False)
    supplementary_max: Mapped[int] = mapped_column(SmallInteger, default=1)
    best_of: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    status: Mapped[str] = mapped_column(String(10), default="active")
    published_at: Mapped[datetime | None] = mapped_column(default=None)
    # the last day the exams cover; pupils in a section that day get its results
    ends_on: Mapped[date | None] = mapped_column(default=None)
    # sections whose results families see
    published_sections: Mapped[list[Any]] = mapped_column(
        server_default=text("'[]'::jsonb"), default=list
    )


class AssessmentComponent(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "assessment_component"
    __table_args__ = (UniqueConstraint("plan_id", "code"),)

    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assessment_plan.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(12))
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(10))  # theory, practical, internal
    max_marks: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    weight: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    term_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("academic_term.id"), default=None)
    position: Mapped[int] = mapped_column(SmallInteger, default=0)


class MarkSheet(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "mark_sheet"
    __table_args__ = (UniqueConstraint("component_id", "section_id", "subject_id"),)

    component_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assessment_component.id", ondelete="CASCADE")
    )
    section_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("section.id"))
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subject.id"))
    status: Mapped[str] = mapped_column(String(10), default="open")
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    submitted_at: Mapped[datetime | None] = mapped_column(default=None)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    approved_at: Mapped[datetime | None] = mapped_column(default=None)
    # everyone who entered or changed a mark here; none of them approves the sheet
    editors: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"), default=list)


class MarkEntry(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "mark_entry"
    __table_args__ = (UniqueConstraint("sheet_id", "student_id"),)

    sheet_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mark_sheet.id", ondelete="CASCADE"))
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    marks: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), default=None)
    absent: Mapped[bool] = mapped_column(default=False)
    exempt: Mapped[bool] = mapped_column(default=False)
    remark: Mapped[str | None] = mapped_column(String(200), default=None)


class ExamResult(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "exam_result"
    __table_args__ = (UniqueConstraint("plan_id", "student_id"),)

    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assessment_plan.id", ondelete="CASCADE"))
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    section_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("section.id"))
    subjects: Mapped[list[Any]]
    percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), default=None)
    grade: Mapped[str | None] = mapped_column(String(8), default=None)
    result: Mapped[str] = mapped_column(String(14))  # pass, supplementary, fail, incomplete
    missing: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    computed_at: Mapped[datetime]
    published: Mapped[bool] = mapped_column(default=False)
    remark: Mapped[str | None] = mapped_column(String(300), default=None)


class HpcEntry(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "hpc_entry"
    __table_args__ = (UniqueConstraint("student_id", "year_id", "term", "goal", "source"),)

    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    year_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("academic_year.id"))
    term: Mapped[int] = mapped_column(SmallInteger)
    goal: Mapped[str] = mapped_column(String(24))
    source: Mapped[str] = mapped_column(String(8))
    level: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(String(500), default=None)
    author_id: Mapped[uuid.UUID | None] = mapped_column(default=None)


class SupplementaryMark(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    """A supplementary (compartment) exam in one subject a pupil didn't pass."""

    __tablename__ = "supplementary_mark"
    __table_args__ = (UniqueConstraint("plan_id", "student_id", "subject"),)

    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assessment_plan.id", ondelete="CASCADE"), index=True
    )
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("student.id"), index=True)
    subject: Mapped[str] = mapped_column(String(20))  # the subject code, as results name it
    marks: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), default=None)
    max_marks: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    absent: Mapped[bool] = mapped_column(default=False)
    # entered, then approved by someone who didn't enter it; only approved marks count
    status: Mapped[str] = mapped_column(String(10), default="entered")
    editors: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"), default=list)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    approved_at: Mapped[datetime | None] = mapped_column(default=None)
