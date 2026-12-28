"""
Users module models — multi-tenant optimized.

Email and username are unique PER institute, not globally.
"""

from sqlalchemy import Column, Integer, String, SmallInteger, Text, Date, ForeignKey, \
    CheckConstraint, UniqueConstraint, DateTime
from sqlalchemy.sql import func
from core.database import Base
from core.base_models import InstituteMixin


class Users(InstituteMixin, Base):
    """
    Platform user covering all roles (Super Admin, Admin, Teacher, Student, Parent).

    Multi-tenancy note:
    - email is UNIQUE per institute — same email can exist in different institutes.
    - username is UNIQUE per institute — avoids global clashes.
    - academic_year stores the user's currently selected active academic year (preference).
    """
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    username = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False)
    password = Column(String(255), nullable=False)
    first_name = Column(String(30), nullable=True)
    middle_name = Column(String(30), nullable=True)
    last_name = Column(String(30), nullable=True)
    role = Column(Integer, nullable=False)
    last_login = Column(DateTime(timezone=True), nullable=True)
    address = Column(Text, nullable=True)
    phone_number = Column(String(20), nullable=True)
    profile_picture = Column(String(255), nullable=True)
    city = Column(Integer, nullable=True)
    state = Column(Integer, nullable=True)
    country = Column(Integer, nullable=True)
    pincode = Column(Integer, nullable=True)
    aadhaar_number = Column(String(12), nullable=True)
    pan_number = Column(String(10), nullable=True)
    dob = Column(Date, nullable=True)
    gender = Column(String(10), nullable=True)
    blood_group = Column(String(5), nullable=True)
    caste = Column(String(50), nullable=True)
    religion = Column(String(50), nullable=True)
    # 0 = default password not yet changed (FE should prompt change), 1 = changed
    login_flag = Column(SmallInteger, default=0, nullable=False)
    # Currently selected active academic year (user preference/session)
    academic_year = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        # Email unique per-institute, not globally
        UniqueConstraint("email", "institute_id", name="uq_users_email_institute"),
        # Username unique per-institute
        UniqueConstraint("username", "institute_id", name="uq_users_username_institute"),
    )


class Students(InstituteMixin, Base):
    """Extended profile for student users linked to a Users record."""
    __tablename__ = "students"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    admission_no = Column(String(50), nullable=False)
    class_id = Column(Integer, ForeignKey("course.id", ondelete="SET NULL"), nullable=True)
    section_id = Column(Integer, ForeignKey("section.id", ondelete="SET NULL"), nullable=True)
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

    __table_args__ = (
        # Admission number unique per institute
        UniqueConstraint("admission_no", "institute_id", name="uq_students_admission_institute"),
    )


class Parents(InstituteMixin, Base):
    """Links a parent user to a student user."""
    __tablename__ = "parents"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    parent_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    student_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    relation = Column(String(50), nullable=True)
    phone = Column(String(15), nullable=True)
    occupation = Column(String(100), nullable=True)

    __table_args__ = (
        CheckConstraint("relation IN ('father', 'mother', 'guardian')", name="ck_parents_relation"),
        UniqueConstraint("student_user_id", "parent_user_id", name="uq_parents_student_parent"),
    )
