import uuid

from sqlalchemy import Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, TimestampMixin


class FileObject(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "file_object"

    school_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    # Long enough for the Excel type (application/vnd.openxmlformats-...sheet).
    content_type: Mapped[str] = mapped_column(String(100))
    original_name: Mapped[str | None] = mapped_column(String(200), default=None)
    scan_status: Mapped[str] = mapped_column(String(12), default="clean")  # clean, pending


class IdSequence(IdMixin, OrgScoped, Base):
    """Gapless numbers per school, kind and year: admission numbers, TC serials and so on."""

    __tablename__ = "id_sequence"
    __table_args__ = (UniqueConstraint("school_id", "kind", "year"),)

    school_id: Mapped[uuid.UUID] = mapped_column(index=True)
    kind: Mapped[str] = mapped_column(String(20))
    year: Mapped[int] = mapped_column(Integer, default=0)
    next_value: Mapped[int] = mapped_column(Integer, default=1)
