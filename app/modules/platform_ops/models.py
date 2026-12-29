"""SkoolHaus's own support staff. Not tenant data, and never a school role."""

from datetime import datetime

from sqlalchemy import BigInteger, String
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
    last_sign_in_at: Mapped[datetime | None] = mapped_column(default=None)
