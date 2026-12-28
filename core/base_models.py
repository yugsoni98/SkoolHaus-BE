"""
Base SQLAlchemy mixin classes providing common fields for all models.

Inheritance hierarchy:
    TimestampMixin           → created_at, updated_at
    AuditMixin               → TimestampMixin + created_by, updated_by, status
    InstituteMixin           → AuditMixin + institute_id
    AcademicMixin            → InstituteMixin + academic_year

Usage per model:
    LoginInfo                → TimestampMixin
    Institute, Role,
    RolePermission           → AuditMixin
    AcademicYear,
    Users, Students, Parents → InstituteMixin
    Course, Section, Subject → AcademicMixin
"""

import datetime
from sqlalchemy import Column, Integer, DateTime, SmallInteger
from sqlalchemy.sql import func


class TimestampMixin:
    """Provides created_at and updated_at columns."""
    created_at = Column(
        DateTime(timezone=True),
        default=datetime.datetime.now,
        server_default=func.now(),
        nullable=False,
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=datetime.datetime.now,
        onupdate=datetime.datetime.now,
        nullable=True,
    )


class AuditMixin(TimestampMixin):
    """Extends TimestampMixin with audit and soft-delete fields."""
    created_by = Column(Integer, nullable=False, default=0)
    updated_by = Column(Integer, nullable=False, default=0)
    # status: 1=active, 0=deleted/inactive, 2=draft (module-specific)
    status = Column(SmallInteger, nullable=False, default=1)


class InstituteMixin(AuditMixin):
    """Extends AuditMixin with multi-tenancy institute_id."""
    institute_id = Column(Integer, nullable=False)


class AcademicMixin(InstituteMixin):
    """Extends InstituteMixin with academic_year (FK to academic_year.id)."""
    academic_year = Column(Integer, nullable=False)
