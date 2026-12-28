"""Import every model so Alembic and the registry see the full metadata."""

from app.core.db.base import Base


def load_all_models() -> type[Base]:
    # Modules add their models here as they are built (B0.4 onwards).
    return Base
