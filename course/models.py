"""
Course module models.
"""

from sqlalchemy import Column, Integer, String
from core.database import Base
from core.base_models import AcademicMixin


class Course(AcademicMixin, Base):
    """A class/grade within an academic year (e.g. Class 10, Grade A)."""
    __tablename__ = "course"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)


class Section(AcademicMixin, Base):
    """A section/division within a course (e.g. Section A, Section B)."""
    __tablename__ = "section"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    course_id = Column(Integer, nullable=False)
    capacity = Column(Integer, nullable=False)