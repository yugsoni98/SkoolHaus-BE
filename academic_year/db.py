# Compatibility shim — re-exports from the centralized database module.
from core.database import Base, get_db, engine, SessionLocal  # noqa: F401
