"""Request-scoped sessions: one transaction per request, tenant applied right after BEGIN."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.engine import get_sessionmaker
from app.core.db.tenant import apply_tenant, maybe_tenant


@asynccontextmanager
async def unit_of_work() -> AsyncIterator[AsyncSession]:
    """Open a session, begin, apply the current tenant, commit or roll back."""
    session = get_sessionmaker()()
    try:
        async with session.begin():
            ctx = maybe_tenant()
            await apply_tenant(session, ctx.org_id if ctx else None)
            yield session
    finally:
        await session.close()
