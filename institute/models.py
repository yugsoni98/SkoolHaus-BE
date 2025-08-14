from sqlalchemy import Column, Integer, String, DateTime
import datetime
import secrets
from institute.db import Base
from core.utils import hash_password

class Modules(Base):
    __tablename__ = "modules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)

class SubModules(Base):
    __tablename__ = "sub_modules"

    id = Column(Integer, primary_key=True, index=True)
    module_id = Column(Integer, nullable=False)
    name = Column(String(100), unique=True, nullable=False)

class Roles(Base):
    __tablename__ = "roles"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    institute_id = Column(Integer, nullable=False, default=0)
    module_ids = Column(String(255), nullable=True)
    sub_module_ids = Column(String(255), nullable=True)
    status = Column(Integer, default=1)

class Institute(Base):
    __tablename__ = "institutes"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), unique=True, nullable=False)
    address = Column(String(255), nullable=True)
    phone_number = Column(String(20), nullable=True)
    email = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.now)
    updated_at = Column(DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now)
    module_ids = Column(String(255), nullable=True)
    type = Column(Integer, default=0)  # 0 for school, 1 for college
    status = Column(Integer, default=1)
    prefix = Column(String(10), nullable=True)
    logo = Column(String(255), nullable=True)
    website = Column(String(255), nullable=True)
    established_year = Column(Integer, nullable=True)

    def create_admin(self, session):
        username = f"{self.name.replace(' ', '_').lower()[0:5]}_admin_{self.id}"
        from users.models import Users
        admin = Users(
            username=username,
            email=self.email,
            password=hash_password("admin123"),  # Default password, should be changed
            role=2,  # Assuming 2 is the admin role
            institute_id=self.id,
            status=1,
            created_at=datetime.datetime.now(),
            updated_at=datetime.datetime.now()
        )
        session.add(admin)
        session.commit()
        session.refresh(admin)
        return admin
    

    