"""Organisation (the tenant), its schools, and where each tenant's data lives."""

import uuid
from typing import Any

from sqlalchemy import String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, TimestampMixin


class Organisation(IdMixin, TimestampMixin, ActorMixin, Base):
    """The paying tenant: a trust, society or single school. RLS is on `id`."""

    __tablename__ = "organisation"
    __tenant_scoped__ = True

    name: Mapped[dict[str, str]]
    kind: Mapped[str] = mapped_column(String(20), default="single_school")
    status: Mapped[str] = mapped_column(String(20), default="active")
    default_language: Mapped[str] = mapped_column(String(10), default="en")
    timezone: Mapped[str] = mapped_column(String(40), default="Asia/Kolkata")
    allow_support_access: Mapped[bool] = mapped_column(default=True)


class School(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "school"
    __table_args__ = (UniqueConstraint("org_id", "code"),)

    name: Mapped[dict[str, str]]
    code: Mapped[str] = mapped_column(String(20))
    udise_code: Mapped[str | None] = mapped_column(String(20), default=None)
    board_affiliations: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    address: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(20), default="active")


class TenantRoute(TimestampMixin, Base):
    """Which database cluster holds an organisation's rows. Platform-only table."""

    __tablename__ = "tenant_route"

    org_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    database_key: Mapped[str] = mapped_column(String(40), default="shared")
