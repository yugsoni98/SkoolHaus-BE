"""comms: templates, provider accounts, messages, push devices, notices and receipts

Revision ID: 0027
Revises: 0026
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "message_template",
    "comms_provider",
    "message",
    "push_device",
    "notice",
    "notice_receipt",
)


def upgrade() -> None:
    op.create_table(
        "message_template",
        *tenant_cols(school=False),
        sa.Column("school_id", U, index=True),
        sa.Column("key", sa.String(40), nullable=False),
        sa.Column("channel", sa.String(10), nullable=False),
        sa.Column("language", sa.String(10), nullable=False),
        sa.Column("subject", sa.String(150)),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("dlt_template_id", sa.String(30)),
        sa.Column("sender", sa.String(20)),
        sa.Column("whatsapp_name", sa.String(80)),
        sa.Column("whatsapp_language", sa.String(10)),
        sa.Column("category", sa.String(16), nullable=False, server_default="utility"),
        sa.Column("status", sa.String(10), nullable=False, server_default="approved"),
        *stamps(),
        sa.UniqueConstraint(
            "org_id", "school_id", "key", "channel", "language", postgresql_nulls_not_distinct=True
        ),
    )
    op.create_table(
        "comms_provider",
        *tenant_cols(),
        sa.Column("channel", sa.String(10), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("config", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("secret", sa.Text()),  # encrypted
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *stamps(),
        sa.UniqueConstraint("school_id", "channel"),
    )
    op.create_table(
        "message",
        *tenant_cols(),
        sa.Column("key", sa.String(40), nullable=False),
        sa.Column("student_id", U, index=True),
        sa.Column("guardian_id", U),
        sa.Column("account_id", U),
        sa.Column("channel", sa.String(10), nullable=False),
        sa.Column("provider", sa.String(16)),
        sa.Column("address", sa.Text()),  # encrypted
        sa.Column("language", sa.String(10), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("variables", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("reason", sa.String(120)),
        sa.Column("provider_id", sa.String(120)),
        sa.Column("cost", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("fallback_of", U, sa.ForeignKey("message.id")),
        sa.Column("dedupe", sa.String(120)),
        sa.Column("hold_until", TS),
        sa.Column("sent_at", TS),
        sa.Column("delivered_at", TS),
        sa.Column("read_at", TS),
        *stamps(),
        sa.UniqueConstraint("org_id", "dedupe"),
    )
    op.create_index("ix_message_provider_id", "message", ["provider", "provider_id"])
    op.create_index("ix_message_status", "message", ["status", "sent_at"])
    op.create_table(
        "push_device",
        *tenant_cols(school=False),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, index=True),
        sa.Column("platform", sa.String(10), nullable=False),
        sa.Column("token", sa.Text(), nullable=False),  # encrypted
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("last_seen", TS, nullable=False, server_default=sa.func.now()),
        *stamps(),
    )
    op.create_table(
        "notice",
        *tenant_cols(),
        sa.Column("title", J, nullable=False),
        sa.Column("body", J, nullable=False),
        sa.Column("audience", sa.String(10), nullable=False),
        sa.Column("class_ids", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("section_ids", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("needs_ack", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(10), nullable=False, server_default="draft"),
        sa.Column("published_at", TS),
        sa.Column("published_by", U),
        *stamps(),
    )
    op.create_table(
        "notice_receipt",
        *tenant_cols(),
        sa.Column("notice_id", U, sa.ForeignKey("notice.id", ondelete="CASCADE"), nullable=False),
        sa.Column("account_id", U, sa.ForeignKey("user_account.id"), nullable=False, index=True),
        sa.Column("read_at", TS),
        sa.Column("acked_at", TS),
        *stamps(),
        sa.UniqueConstraint("notice_id", "account_id"),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in reversed(TABLES):
        disable_tenant_rls(t)
        op.drop_table(t)
