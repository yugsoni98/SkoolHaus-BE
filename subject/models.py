"""
Subject module models.
"""

from sqlalchemy import Column, Integer, String
from core.database import Base
from core.base_models import AcademicMixin


class Subject(AcademicMixin, Base):
    """
    A subject taught in a course/section.
    subject_type: 0=mandatory(all sections), 1=mandatory(specific section),
                  2=optional(specific section), 3=elective
    section_id: 0 means applies to all sections of the course (mandatory subject).
    """
    __tablename__ = "subjects"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), index=True)
    code = Column(String(50), nullable=True)
    subject_type = Column(Integer, nullable=False)
    course_id = Column(Integer, nullable=False)
    section_id = Column(Integer, nullable=False, default=0)