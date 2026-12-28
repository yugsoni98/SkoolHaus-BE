"""Permission catalogue, roles, and who holds which role over what scope."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, TimestampMixin


class Permission(Base):
    __tablename__ = "permission"

    code: Mapped[str] = mapped_column(String(80), primary_key=True)
    module_key: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(String(200))
    sensitive: Mapped[bool] = mapped_column(Boolean, default=False)
    synced_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Role(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "role"
    __table_args__ = (UniqueConstraint("org_id", "template_key"),)

    name: Mapped[dict[str, str]]
    template_key: Mapped[str | None] = mapped_column(String(40), default=None)
    system: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_required: Mapped[bool] = mapped_column(Boolean, default=False)
    template_version: Mapped[int] = mapped_column(default=1)


class RolePermission(TimestampMixin, OrgScoped, Base):
    __tablename__ = "role_permission"

    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("role.id", ondelete="CASCADE"), primary_key=True
    )
    code: Mapped[str] = mapped_column(ForeignKey("permission.code"), primary_key=True)


class RoleAssignment(IdMixin, TimestampMixin, OrgScoped, Base):
    __tablename__ = "role_assignment"

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), index=True)
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("role.id"), index=True)
    scope_type: Mapped[str] = mapped_column(
        String(20)
    )  # organisation, schools, sections, children, self
    school_ids: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    valid_from: Mapped[datetime] = mapped_column(server_default=func.now())
    valid_until: Mapped[datetime | None] = mapped_column(default=None)
    granted_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
