"""Organisation (the tenant), its schools, and where each tenant's data lives."""

import uuid
from typing import Any

from sqlalchemy import String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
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
    branding: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class School(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "school"
    __table_args__ = (UniqueConstraint("org_id", "code"),)

    name: Mapped[dict[str, str]]
    code: Mapped[str] = mapped_column(String(20))
    udise_code: Mapped[str | None] = mapped_column(String(20), default=None)
    board_affiliations: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    address: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    short_name: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    medium: Mapped[list[Any]] = mapped_column(server_default=text("'[\"en\"]'::jsonb"))
    timezone: Mapped[str] = mapped_column(String(40), default="Asia/Kolkata")
    # Monday = 0. Saturdays off lists which Saturdays of the month (1 to 5) are holidays.
    working_days: Mapped[list[Any]] = mapped_column(
        server_default=text("'[0, 1, 2, 3, 4, 5]'::jsonb")
    )
    saturdays_off: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    branding: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    custom: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(20), default="active")


class TenantRoute(TimestampMixin, Base):
    """Which database cluster holds an organisation's rows. Platform-only table."""

    __tablename__ = "tenant_route"

    org_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    database_key: Mapped[str] = mapped_column(String(40), default="shared")


class Language(Base):
    __tablename__ = "language"

    code: Mapped[str] = mapped_column(String(8), primary_key=True)
    native_name: Mapped[str] = mapped_column(String(40))
    english_name: Mapped[str] = mapped_column(String(40))
    indian: Mapped[bool]


class GradeLevel(Base):
    __tablename__ = "grade_level"

    code: Mapped[str] = mapped_column(String(8), primary_key=True)
    position: Mapped[int]
    stage: Mapped[str] = mapped_column(String(16))
    default_name: Mapped[str] = mapped_column(String(40))


class BoardRule(Base):
    __tablename__ = "board_rule"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    board: Mapped[str] = mapped_column(String(16))
    grades: Mapped[list[Any]]
    kind: Mapped[str] = mapped_column(String(32))
    params: Mapped[dict[str, Any]]
    description: Mapped[str] = mapped_column(String(200))


class SettingValue(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "setting_value"

    school_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    module_key: Mapped[str] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(String(64))
    value: Mapped[Any] = mapped_column(JSONB)


class CustomFieldDefinition(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "custom_field_definition"
    __table_args__ = (UniqueConstraint("org_id", "entity", "key"),)

    school_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    entity: Mapped[str] = mapped_column(String(16))
    key: Mapped[str] = mapped_column(String(40))
    label: Mapped[dict[str, str]]
    field_type: Mapped[str] = mapped_column(String(16))
    required: Mapped[bool] = mapped_column(default=False)
    rules: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    read_permission: Mapped[str | None] = mapped_column(String(80), default=None)
    sensitive_tag: Mapped[str | None] = mapped_column(String(20), default=None)
    position: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(String(12), default="active")
