"""
Institute module models.
"""

import datetime
from sqlalchemy import Column, Integer, String, DateTime, SmallInteger, UniqueConstraint
from core.database import Base
from core.base_models import AuditMixin
from core.utils import hash_password


class Modules(Base):
    """System-level feature modules (e.g. Institute Management, Role Management)."""
    __tablename__ = "modules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)


class SubModules(Base):
    """Sub-features within a module (e.g. Add Institute, View Institute)."""
    __tablename__ = "sub_modules"

    id = Column(Integer, primary_key=True, index=True)
    module_id = Column(Integer, nullable=False)
    name = Column(String(100), unique=True, nullable=False)


class InstituteModule(Base):
    """
    Join table: which feature modules are enabled for each institute.
    Replaces the old comma-separated module_ids column on institutes.
    """
    __tablename__ = "institute_modules"

    institute_id = Column(Integer, nullable=False, primary_key=True)
    module_id = Column(Integer, nullable=False, primary_key=True)


class Role(AuditMixin, Base):
    """Roles scoped to an institute (institute_id=0 means system/global role)."""
    __tablename__ = "roles"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    description = Column(String(255), nullable=True)
    institute_id = Column(Integer, nullable=False, default=0)

    def add_permissions(self, session, permissions, current_user):
        """Upsert sub-module permissions for this role in the given institute."""
        institute_id = current_user.institute_id

        # Remove all existing permissions for this role+institute, then re-insert
        session.query(RoleSubModulePermission).filter(
            RoleSubModulePermission.role_id == self.id,
            RoleSubModulePermission.institute_id == institute_id,
        ).delete(synchronize_session=False)

        for perm in permissions:
            module_id = getattr(perm, "module_id", None)
            sub_module_ids = getattr(perm, "sub_module_ids", None) or []
            if not module_id or not sub_module_ids:
                continue
            for smid in sub_module_ids:
                row = RoleSubModulePermission(
                    role_id=self.id,
                    sub_module_id=int(smid),
                    institute_id=institute_id,
                    created_by=current_user.id,
                    updated_by=current_user.id,
                )
                session.add(row)

        session.commit()


class RoleSubModulePermission(Base):
    """
    Join table: which sub-modules a role can access, per institute.
    Replaces the old comma-string role_permission table.
    """
    __tablename__ = "role_sub_module_permission"

    id = Column(Integer, primary_key=True, index=True)
    role_id = Column(Integer, nullable=False)
    sub_module_id = Column(Integer, nullable=False)
    institute_id = Column(Integer, nullable=False)
    created_by = Column(Integer, nullable=False, default=0)
    updated_by = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.datetime.now)
    updated_at = Column(DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now)

    __table_args__ = (
        UniqueConstraint("role_id", "sub_module_id", "institute_id", name="uq_role_submodule_institute"),
    )


class Institute(AuditMixin, Base):
    """
    An educational institution (school/college).
    Enabled modules are stored in institute_modules join table (not on this model).
    """
    __tablename__ = "institutes"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), unique=True, nullable=False)
    address = Column(String(255), nullable=True)
    phone_number = Column(String(20), nullable=True)
    email = Column(String(255), nullable=True)
    type = Column(SmallInteger, default=0)          # 0=school, 1=college
    prefix = Column(String(10), nullable=True)
    logo = Column(String(255), nullable=True)
    website = Column(String(255), nullable=True)
    established_year = Column(Integer, nullable=True)

    def get_module_ids(self, session) -> list[int]:
        """Return list of enabled module IDs for this institute."""
        rows = session.query(InstituteModule.module_id).filter(
            InstituteModule.institute_id == self.id
        ).all()
        return [r.module_id for r in rows]

    def set_modules(self, session, module_ids: list[int]):
        """Replace enabled modules for this institute (delete + insert)."""
        session.query(InstituteModule).filter(
            InstituteModule.institute_id == self.id
        ).delete(synchronize_session=False)
        for mid in module_ids:
            session.add(InstituteModule(institute_id=self.id, module_id=mid))
        session.flush()

    def create_admin(self, session):
        """Auto-create an Admin user when a new institute is registered."""
        username = f"{self.name.split(' ')[0].lower()}{self.id}"
        from users.models import Users
        admin = Users(
            username=username,
            email=self.email,
            password=hash_password("admin123"),  # Forced change on first login via login_flag
            role=2,
            institute_id=self.id,
            status=1,
            login_flag=0,
            academic_year=0,
            created_by=0,
            updated_by=0,
        )
        session.add(admin)
        session.commit()
        session.refresh(admin)
        return admin

    def setup_role_permission(self, session, module_ids: list[int]):
        """Grant Admin role all sub-module permissions for enabled modules."""
        all_sub_modules = session.query(SubModules).filter(
            SubModules.module_id.in_(module_ids)
        ).all()

        rows = [
            RoleSubModulePermission(
                role_id=2,
                sub_module_id=sub.id,
                institute_id=self.id,
                created_by=0,
                updated_by=0,
            )
            for sub in all_sub_modules
        ]

        if rows:
            session.bulk_save_objects(rows)
            session.commit()

        return rows
