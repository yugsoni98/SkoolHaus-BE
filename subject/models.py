from datetime import datetime
from subject.db import Base
from sqlalchemy import Column, Integer, String, DateTime

class Subject(Base):
    __tablename__ = "subjects"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    subject_type = Column(Integer, nullable=False)
    institute_id = Column(Integer, nullable=False)
    academic_year = Column(Integer, nullable=False)
    course_id = Column(Integer, nullable=False)
    section_id = Column(Integer, nullable=False)
    created_by = Column(Integer, nullable=False)
    updated_by = Column(Integer, nullable=False)
    status = Column(Integer, default=1)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)