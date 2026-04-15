"""
Academic Year module models.
"""

from sqlalchemy import Column, Integer, String, Date
from core.database import Base
from core.base_models import InstituteMixin


class AcademicYear(InstituteMixin, Base):
    """
    Represents an academic session for an institute (e.g. 2024-2025).
    status: 1=active, 0=deleted, 2=archived
    """
    __tablename__ = "academic_year"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)      # auto-generated: "{start_year}-{end_year}"
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
