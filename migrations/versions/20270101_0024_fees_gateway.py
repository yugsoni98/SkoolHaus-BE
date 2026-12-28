"""fees: payment gateway accounts, orders, webhook inbox, refunds, reconciliation issues

Revision ID: 0024
Revises: 0023
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.columns import TS, J, U, stamps, tenant_cols
from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("gateway_account", "gateway_order", "webhook_inbox", "fee_refund", "recon_issue")
P = sa.BigInteger()


def upgrade() -> None:
    op.create_table(
        "gateway_account",
        *tenant_cols(),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("key_id", sa.String(80), nullable=False),
        sa.Column("key_secret", sa.Text(), nullable=False),  # encrypted
        sa.Column("webhook_secret", sa.Text(), nullable=False),  # encrypted
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *stamps(),
        sa.UniqueConstraint("school_id", "provider"),
    )
    op.create_table(
        "gateway_order",
        *tenant_cols(),
        sa.Column("student_id", U, sa.ForeignKey("student.id"), nullable=False, index=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("provider_order_id", sa.String(60), nullable=False, unique=True),
        sa.Column("amount", P, nullable=False),
        sa.Column("whole_family", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(12), nullable=False, server_default="created"),
        sa.Column("payment_id", U, sa.ForeignKey("payment.id")),
        sa.Column("expires_at", TS, nullable=False),
        *stamps(),
        sa.CheckConstraint("amount > 0", name="amount_positive"),
    )
    op.create_table(
        "webhook_inbox",
        *tenant_cols(school=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("event_id", sa.String(80), nullable=False),
        sa.Column("event", sa.String(60), nullable=False),
        sa.Column("payload", J, nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="received"),
        sa.Column("error", sa.String(200)),
        sa.Column("processed_at", TS),
        *stamps(),
        sa.UniqueConstraint("org_id", "provider", "event_id"),
    )
    op.create_table(
        "fee_refund",
        *tenant_cols(),
        sa.Column("payment_id", U, sa.ForeignKey("payment.id"), nullable=False, index=True),
        sa.Column("amount", P, nullable=False),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("method", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("provider_refund_id", sa.String(60), unique=True),
        *stamps(),
        sa.CheckConstraint("amount > 0", name="amount_positive"),
    )
    op.create_table(
        "recon_issue",
        *tenant_cols(),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("on_date", sa.Date(), nullable=False),
        sa.Column("gateway_order_id", U, sa.ForeignKey("gateway_order.id")),
        sa.Column("payment_id", U, sa.ForeignKey("payment.id")),
        sa.Column("detail", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("resolved_at", TS),
        sa.Column("resolution", sa.String(300)),
        *stamps(),
        sa.UniqueConstraint(
            "kind", "gateway_order_id", "payment_id", "on_date", postgresql_nulls_not_distinct=True
        ),
    )
    for t in TABLES:
        enable_tenant_rls(t)


def downgrade() -> None:
    for t in reversed(TABLES):
        disable_tenant_rls(t)
        op.drop_table(t)
