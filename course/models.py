from sqlalchemy import Column, Integer, String, DateTime
import datetime
import secrets
from course.db import Base

class Course(Base):
    __tablename__ = "course"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.now)
    updated_at = Column(DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now)
    created_by = Column(Integer, nullable=False)
    updated_by = Column(Integer, nullable=False)
    institute_id = Column(Integer, nullable=False)
    status = Column(Integer, default=1)
    academic_year = Column(Integer, nullable=False)

class Section(Base):
    __tablename__ = "section"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.now)
    updated_at = Column(DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now)
    created_by = Column(Integer, nullable=False)
    updated_by = Column(Integer, nullable=False)
    institute_id = Column(Integer, nullable=False)
    status = Column(Integer, default=1)
    academic_year = Column(Integer, nullable=False)
    capacity = Column(Integer, nullable=False)
    course_id = Column(Integer, nullable=False)