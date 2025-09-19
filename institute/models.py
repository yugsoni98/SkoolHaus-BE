from sqlalchemy import Column, Integer, String, DateTime, UniqueConstraint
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

class Role(Base):
    __tablename__ = "roles"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    institute_id = Column(Integer, nullable=False, default=0)
    description = Column(String(255), nullable=True)
    status = Column(Integer, default=1)

    def add_permissions(self, session, permissions, current_user):
        already_exists = session.query(RolePermission).filter(
            RolePermission.role_id == self.id,
            RolePermission.institute_id == current_user.institute_id,
            RolePermission.status == 1
        ).first()
        #update existing permissions
        
        # Build lists and join once to avoid missing separators between iterations
        module_ids_list = []
        sub_module_ids_list = []
        for perm in permissions:
            module_id = getattr(perm, "module_id", None)
            sub_module_ids = getattr(perm, "sub_module_ids", None)
            if not module_id or not sub_module_ids:
                continue
            module_ids_list.append(str(module_id))
            sub_module_ids_list.extend(map(str, sub_module_ids))

        module_ids_str = ",".join(module_ids_list)
        sub_module_ids_str = ",".join(sub_module_ids_list)

        if already_exists:
            already_exists.module_ids = module_ids_str
            already_exists.sub_module_ids = sub_module_ids_str
            already_exists.updated_by = current_user.id if current_user else 0
            session.add(already_exists)
            session.commit()
            return
        role_permission = RolePermission(
            role_id=self.id,
            module_ids=module_ids_str,
            sub_module_ids=sub_module_ids_str,
            institute_id=current_user.institute_id,
            status=1,
            created_by=current_user.id if current_user else 0,
            updated_by=current_user.id if current_user else 0
        )

        session.add(role_permission)
        session.commit()


class RolePermission(Base):
    __tablename__ = "role_permission"

    id = Column(Integer, primary_key=True, index=True)
    role_id = Column(Integer, nullable=False)
    module_ids = Column(String(255), nullable=False)
    sub_module_ids = Column(String(255), nullable=False)
    institute_id = Column(Integer, nullable=False)
    status = Column(Integer, default=1)
    created_by = Column(Integer, nullable=False)
    updated_by = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.now)
    updated_at = Column(DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now)

    __table_args__ = (
        UniqueConstraint(
            "role_id", "module_ids", "sub_module_ids", "institute_id", "status",
            name="uq_role_permission"
        ),
    )

    
class Institute(Base):
    __tablename__ = "institutes"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), unique=True, nullable=False)
    address = Column(String(255), nullable=True)
    phone_number = Column(String(20), nullable=True)
    email = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.now)
    updated_at = Column(DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now)
    created_by = Column(Integer, nullable=True)
    updated_by = Column(Integer, nullable=True)
    module_ids = Column(String(255), nullable=True)
    type = Column(Integer, default=0)  # 0 for school, 1 for college
    status = Column(Integer, default=1)
    prefix = Column(String(10), nullable=True)
    logo = Column(String(255), nullable=True)
    website = Column(String(255), nullable=True)
    established_year = Column(Integer, nullable=True)

    def create_admin(self, session):
        username = f"{self.name.split(' ')[0].lower()}{self.id}"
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
    
    def setup_role_permission(self,session):
        all_modules = self.module_ids.split(",") if self.module_ids else []

        all_sub_modules = session.query(SubModules).filter(SubModules.module_id.in_(all_modules))
        role_permission = RolePermission(
            role_id=2,  # Assuming 2 is the admin role
            module_ids=",".join(all_modules),
            sub_module_ids=",".join([str(sub.id) for sub in all_sub_modules]),
            institute_id=self.id,
            status=1,
            created_by=0,  # Assuming system user
            updated_by=0  # Assuming system user

        )

        session.add(role_permission)
        session.commit()
        session.refresh(role_permission)
        return role_permission
