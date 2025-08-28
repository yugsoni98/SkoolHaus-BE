from sqlalchemy import Column, Integer, String, DateTime
import datetime
import secrets
from academic_year.db import Base


class AcademicYear(Base):
    __tablename__ = "academic_year"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    start_date = Column(DateTime, nullable=False)
    end_date = Column(DateTime, nullable=False)
    status = Column(Integer, default=1)  # 1 for active, 0 for inactive
    institute_id = Column(Integer, nullable=False)  # Foreign key to Institute
    created_at = Column(DateTime, default=datetime.datetime.now)
    updated_at = Column(DateTime, default=datetime.datetime.now)
    created_by = Column(Integer, nullable=False)  # Foreign key to User
    updated_by = Column(Integer, nullable=False)  # Foreign key to User
