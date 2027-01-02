"""Request dependencies: who the tenant is, and a database session bound to it.

The tenant comes from a resolver that the access module installs (the signed-in Actor).
Core code never trusts a header or body for the tenant.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, tenant_scope
from app.core.http.errors import NotAuthenticated

TenantResolver = Callable[[Request], Awaitable[TenantContext]]
_resolver: TenantResolver | None = None


def set_tenant_resolver(resolver: TenantResolver) -> None:
    global _resolver
    _resolver = resolver


async def get_tenant(request: Request) -> TenantContext:
    if _resolver is None:
        raise NotAuthenticated()
    return await _resolver(request)


Tenant = Annotated[TenantContext, Depends(get_tenant)]


async def get_tenant_db(ctx: Tenant) -> AsyncIterator[AsyncSession]:
    with tenant_scope(ctx):
        async with unit_of_work() as session:
            yield session


# scope="function": the unit of work commits when the route returns, before the answer is
# sent. With FastAPI's default ("request") it committed after the answer had gone, so a
# client's next request could miss what the last one saved (a structure approved a moment
# ago not found; invoices generated for nobody), and a commit that failed left the client
# told it had succeeded.
TenantDB = Annotated[AsyncSession, Depends(get_tenant_db, scope="function")]
