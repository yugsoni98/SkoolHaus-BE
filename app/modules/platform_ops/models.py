"""SkoolHaus's own support staff. Not tenant data, and never a school role."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base, IdMixin, TimestampMixin


class PlatformOperator(IdMixin, TimestampMixin, Base):
    __tablename__ = "platform_operator"

    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(200))
    totp_secret: Mapped[str] = mapped_column(String(300))  # encrypted with the app key
    last_totp_step: Mapped[int | None] = mapped_column(BigInteger, default=None)
    status: Mapped[str] = mapped_column(String(16), default="active")
    # support: read-only support sessions; admin: may also open one with write access.
    role: Mapped[str] = mapped_column(String(16), default="support")
    last_sign_in_at: Mapped[datetime | None] = mapped_column(default=None)


class PlatformTenant(TimestampMixin, Base):
    """The SkoolHaus team's directory of organisations: one row each, outside tenant data,
    so the console can list them without reading across tenants. The organisation's own
    row stays the record of truth for its status; this copy follows every change."""

    __tablename__ = "platform_tenant"

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organisation.id"), primary_key=True)
    name: Mapped[dict[str, str]]
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="active")
    status_reason: Mapped[str | None] = mapped_column(String(500), default=None)
    status_changed_at: Mapped[datetime | None] = mapped_column(default=None)
    status_changed_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    owner_contact: Mapped[str | None] = mapped_column(String(254), default=None)
    onboarded_by: Mapped[uuid.UUID | None] = mapped_column(default=None)


class OpsEvent(IdMixin, Base):
    """One action of the SkoolHaus team. Only ever added to."""

    __tablename__ = "platform_ops_event"

    operator_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("platform_operator.id"))
    action: Mapped[str] = mapped_column(String(60))
    org_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    target_type: Mapped[str | None] = mapped_column(String(40), default=None)
    target_id: Mapped[str | None] = mapped_column(String(80), default=None)
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
    ip: Mapped[str | None] = mapped_column(String(64), default=None)
    request_id: Mapped[str | None] = mapped_column(String(64), default=None)
    at: Mapped[datetime] = mapped_column(server_default=func.now())
