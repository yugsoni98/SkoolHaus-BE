# Compatibility shim — re-exports from the centralized database module.
# This file is kept to avoid breaking any direct imports that may still reference it.
from core.database import Base, get_db, engine, SessionLocal  # noqa: F401
