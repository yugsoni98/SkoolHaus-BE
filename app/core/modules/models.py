"""The module catalogue and per-school switches."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, SchoolScoped, TimestampMixin


class Module(Base):
    """Catalogue rows written from manifests at startup. Not tenant data."""

    __tablename__ = "module"

    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(12))
    name: Mapped[dict[str, str]]
    synced_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SchoolModule(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "school_module"
    __table_args__ = (UniqueConstraint("school_id", "module_key"),)

    module_key: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(default=True)
    enabled_at: Mapped[datetime | None] = mapped_column(default=None)
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))

    def __repr__(self) -> str:
        return f"<SchoolModule {self.module_key} school={self.school_id} on={self.enabled}>"


__all__ = ["Module", "SchoolModule", "uuid"]
