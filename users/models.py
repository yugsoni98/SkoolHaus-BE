from sqlalchemy import Column, Integer, String, DateTime, SmallInteger, Text, Date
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
