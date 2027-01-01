from alembic import command
from sqlalchemy import create_engine, inspect

from tests.conftest import alembic_config


def test_upgrade_downgrade_upgrade_round_trip() -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    engine = create_engine(cfg.attributes["url"])
    with engine.connect() as c:
        assert "alembic_version" in inspect(c).get_table_names()
    engine.dispose()


def test_backfills_lift_forced_row_level_security() -> None:
    """Tenant tables force row-level security even on the owner role, so an UPDATE in a
    migration sees no rows and a backfill silently does nothing (then a NOT NULL fails on a
    real database, never on the empty test one). Any migration that changes rows has to
    lift it around the statement."""
    import re
    from pathlib import Path

    versions = Path(__file__).resolve().parents[2] / "migrations" / "versions"
    missing = []
    for f in sorted(versions.glob("2027*.py")):
        body = f.read_text()
        changes_rows = re.search(
            r"^\s*(UPDATE|DELETE FROM|INSERT INTO)\s", body, re.M | re.I
        ) or re.search(r"[\"'](UPDATE|DELETE FROM|INSERT INTO)\s", body)
        if changes_rows and "NO FORCE ROW LEVEL SECURITY" not in body:
            missing.append(f.name)
    assert missing == [], f"backfills without lifting FORCE RLS: {missing}"
