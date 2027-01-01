"""Messages to families and staff: templates per language and channel, provider accounts,
each message sent and what became of it, app push devices, and notices with receipts."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import ActorMixin, Base, IdMixin, OrgScoped, SchoolScoped, TimestampMixin

CHANNELS = ("push", "whatsapp", "sms", "email")


class MessageTemplate(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "message_template"

    school_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    key: Mapped[str] = mapped_column(String(40))
    channel: Mapped[str] = mapped_column(String(10))
    language: Mapped[str] = mapped_column(String(10))
    subject: Mapped[str | None] = mapped_column(String(150), default=None)
    body: Mapped[str]
    dlt_template_id: Mapped[str | None] = mapped_column(String(30), default=None)
    sender: Mapped[str | None] = mapped_column(String(20), default=None)
    whatsapp_name: Mapped[str | None] = mapped_column(String(80), default=None)
    whatsapp_language: Mapped[str | None] = mapped_column(String(10), default=None)
    category: Mapped[str] = mapped_column(String(16), default="utility")
    status: Mapped[str] = mapped_column(String(10), default="approved")


class CommsProvider(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "comms_provider"
    __table_args__ = (UniqueConstraint("school_id", "channel"),)

    channel: Mapped[str] = mapped_column(String(10))
    provider: Mapped[str] = mapped_column(String(16))
    config: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    secret: Mapped[str | None] = mapped_column(default=None)
    active: Mapped[bool] = mapped_column(default=True)


class Message(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "message"

    key: Mapped[str] = mapped_column(String(40))
    student_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    guardian_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    account_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    channel: Mapped[str] = mapped_column(String(10))
    provider: Mapped[str | None] = mapped_column(String(16), default=None)
    address: Mapped[str | None] = mapped_column(default=None)
    language: Mapped[str] = mapped_column(String(10))
    body: Mapped[str]
    variables: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str | None] = mapped_column(String(120), default=None)
    provider_id: Mapped[str | None] = mapped_column(String(120), default=None)
    cost: Mapped[int] = mapped_column(default=0)
    fallback_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("message.id"), default=None)
    dedupe: Mapped[str | None] = mapped_column(String(120), default=None)
    hold_until: Mapped[datetime | None] = mapped_column(default=None)
    sent_at: Mapped[datetime | None] = mapped_column(default=None)
    delivered_at: Mapped[datetime | None] = mapped_column(default=None)
    read_at: Mapped[datetime | None] = mapped_column(default=None)


class PushDevice(IdMixin, TimestampMixin, ActorMixin, OrgScoped, Base):
    __tablename__ = "push_device"
    # Per organisation: one phone can be signed in to two trusts and registers in each.
    __table_args__ = (UniqueConstraint("org_id", "token_hash"),)

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), index=True)
    platform: Mapped[str] = mapped_column(String(10))
    token: Mapped[str]
    token_hash: Mapped[str] = mapped_column(String(64))
    last_seen: Mapped[datetime]


class Notice(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "notice"

    title: Mapped[dict[str, str]]
    body: Mapped[dict[str, str]]
    audience: Mapped[str] = mapped_column(String(10))  # school, classes, sections, staff, results
    class_ids: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    section_ids: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    needs_ack: Mapped[bool] = mapped_column(default=False)
    # push, whatsapp, sms: tried in the school's order for each person; push by default
    channels: Mapped[list[Any]] = mapped_column(
        server_default=text("'[\"push\"]'::jsonb"), default=lambda: ["push"]
    )
    status: Mapped[str] = mapped_column(String(10), default="draft")
    published_at: Mapped[datetime | None] = mapped_column(default=None)
    published_by: Mapped[uuid.UUID | None] = mapped_column(default=None)


class NoticeReceipt(IdMixin, TimestampMixin, ActorMixin, SchoolScoped, Base):
    __tablename__ = "notice_receipt"
    __table_args__ = (UniqueConstraint("notice_id", "account_id"),)

    notice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("notice.id", ondelete="CASCADE"))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_account.id"), index=True)
    read_at: Mapped[datetime | None] = mapped_column(default=None)
    acked_at: Mapped[datetime | None] = mapped_column(default=None)
