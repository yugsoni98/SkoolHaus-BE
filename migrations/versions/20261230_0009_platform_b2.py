"""platform for B2: shared lists (language, grade_level, board_rule), settings, custom field
definitions, school profile and branding columns, role template versions

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from migrations.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

U = pg.UUID(as_uuid=True)
TS = sa.DateTime(timezone=True)
J = pg.JSONB()


def _stamps() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", U, nullable=True),
        sa.Column("updated_by", U, nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "language",
        sa.Column("code", sa.String(8), primary_key=True),
        sa.Column("native_name", sa.String(40), nullable=False),
        sa.Column("english_name", sa.String(40), nullable=False),
        sa.Column("indian", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "grade_level",
        sa.Column("code", sa.String(8), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("default_name", sa.String(40), nullable=False),
    )
    op.create_table(
        "board_rule",
        sa.Column("key", sa.String(60), primary_key=True),
        sa.Column("board", sa.String(16), nullable=False),
        sa.Column("grades", J, nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("params", J, nullable=False),
        sa.Column("description", sa.String(200), nullable=False),
    )

    op.create_table(
        "setting_value",
        sa.Column("id", U, primary_key=True),
        sa.Column("org_id", U, nullable=False),
        sa.Column("school_id", U, nullable=True),
        sa.Column("module_key", sa.String(32), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("value", J, nullable=False),
        *_stamps(),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_setting_scope ON setting_value "
        "(org_id, COALESCE(school_id, '00000000-0000-0000-0000-000000000000'::uuid), "
        "module_key, key)"
    )
    enable_tenant_rls("setting_value")

    op.create_table(
        "custom_field_definition",
        sa.Column("id", U, primary_key=True),
        sa.Column("org_id", U, nullable=False, index=True),
        sa.Column("school_id", U, nullable=True),
        sa.Column("entity", sa.String(16), nullable=False),
        sa.Column("key", sa.String(40), nullable=False),
        sa.Column("label", J, nullable=False),
        sa.Column("field_type", sa.String(16), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("rules", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("read_permission", sa.String(80), nullable=True),
        sa.Column("sensitive_tag", sa.String(20), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        *_stamps(),
        sa.UniqueConstraint("org_id", "entity", "key"),
    )
    enable_tenant_rls("custom_field_definition")

    for col in (
        sa.Column("short_name", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("medium", J, nullable=False, server_default=sa.text("'[\"en\"]'::jsonb")),
        sa.Column("timezone", sa.String(40), nullable=False, server_default="Asia/Kolkata"),
        sa.Column(
            "working_days", J, nullable=False, server_default=sa.text("'[0, 1, 2, 3, 4, 5]'::jsonb")
        ),
        sa.Column("saturdays_off", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("branding", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("custom", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
    ):
        op.add_column("school", col)
    op.add_column(
        "organisation",
        sa.Column("branding", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column(
        "role", sa.Column("template_version", sa.Integer(), nullable=False, server_default="1")
    )


def downgrade() -> None:
    op.drop_column("role", "template_version")
    op.drop_column("organisation", "branding")
    for col in (
        "custom",
        "branding",
        "saturdays_off",
        "working_days",
        "timezone",
        "medium",
        "short_name",
    ):
        op.drop_column("school", col)
    disable_tenant_rls("custom_field_definition")
    op.drop_table("custom_field_definition")
    disable_tenant_rls("setting_value")
    op.drop_table("setting_value")
    op.drop_table("board_rule")
    op.drop_table("grade_level")
    op.drop_table("language")
