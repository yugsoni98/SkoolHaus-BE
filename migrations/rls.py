"""Helpers that migrations call to put a table under tenant row-level security."""

from alembic import op


def enable_tenant_rls(table: str, column: str = "org_id") -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        f"USING ({column} = NULLIF(current_setting('app.org_id', true), '')::uuid) "
        f"WITH CHECK ({column} = NULLIF(current_setting('app.org_id', true), '')::uuid)"
    )


def disable_tenant_rls(table: str) -> None:
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
