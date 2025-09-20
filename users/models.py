from sqlalchemy import Column, Integer, String, DateTime, SmallInteger, Text, Date, ForeignKey, CheckConstraint, UniqueConstraint
from sqlalchemy.sql import func
from .db import Base

class Users(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    username = Column(String(255), unique=True, nullable=False)
    email = Column(String(255), unique=True, nullable=False)
    password = Column(String(255), nullable=False)
    first_name = Column(String(30), nullable=True)
    middle_name = Column(String(30), nullable=True)
    last_name = Column(String(30), nullable=True)
    status = Column(SmallInteger, default=1)
    role = Column(Integer, nullable=False)  
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    last_login = Column(DateTime(timezone=True), nullable=True)
    address = Column(Text, nullable=True)
    phone_number = Column(String(20), nullable=True)
    profile_picture = Column(String(255), nullable=True)  
    city = Column(Integer, nullable=True)     
    state = Column(Integer, nullable=True)    
    country = Column(Integer, nullable=True)  
    pincode = Column(Integer, nullable=True)  
    created_by = Column(Integer, nullable=True)
    updated_by = Column(Integer, nullable=True)
    aadhaar_number = Column(String(12), nullable=True)
    pan_number = Column(String(10), nullable=True)
    institute_id = Column(Integer, nullable=False)  
    dob = Column(Date, nullable=True)
    gender = Column(String(10), nullable=True)
    blood_group = Column(String(5), nullable=True)
    caste = Column(String(50), nullable=True)
    religion = Column(String(50), nullable=True)
    login_flag = Column(SmallInteger, default=0)
    academic_year = Column(Integer, nullable=False)


class Students(Base):
    __tablename__ = "students"

    # Integer primary key with autoincrement
    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    admission_no = Column(String(50), unique=True, nullable=False)
    class_id = Column(Integer, nullable=True)
    section_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    father_name = Column(String(100), nullable=True)
    father_phone_number = Column(String(20), nullable=True)
    father_email = Column(String(255), nullable=True)
    mother_name = Column(String(100), nullable=True)
    mother_phone_number = Column(String(20), nullable=True)
    mother_email = Column(String(255), nullable=True)
    guardian_name = Column(String(100), nullable=True)
    guardian_phone_number = Column(String(20), nullable=True)
    guardian_email = Column(String(255), nullable=True)
    guardian_address = Column(Text, nullable=True)
    guardian_relation = Column(String(50), nullable=True)
    rte = Column(SmallInteger, default=0)
    institute_id = Column(Integer, nullable=False)
    status = Column(SmallInteger, default=1)


class Parents(Base):
    __tablename__ = "parents"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    parent_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    student_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    relation = Column(String(50), nullable=True)
    phone = Column(String(15), nullable=True)
    occupation = Column(String(100), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    status = Column(SmallInteger, default=1)
    institute_id = Column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("relation IN ('father', 'mother', 'guardian')", name="ck_parents_relation"),
        UniqueConstraint("student_user_id", "parent_user_id", "status", name="uq_parents_student_parent_status"),
    )
