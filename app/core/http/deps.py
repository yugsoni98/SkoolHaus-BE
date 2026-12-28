"""Request dependencies: who the tenant is, and a database session bound to it."""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, tenant_scope
from app.core.http.errors import NotAuthenticated, ValidationFailed


def _parse_uuid(value: str, header: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise ValidationFailed(f"{header} must be a UUID") from exc


async def get_tenant(request: Request) -> TenantContext:
    """B0: tenant from a dev-only header. B1 replaces this with the verified access token."""
    settings = get_settings()
    raw = request.headers.get("x-dev-org-id")
    if not settings.dev_tenant_header or settings.is_deployed or not raw:
        raise NotAuthenticated()
    org_id = _parse_uuid(raw, "X-Dev-Org-Id")
    school_raw = request.headers.get("x-school-id")
    school_id = _parse_uuid(school_raw, "X-School-Id") if school_raw else None
    request.state.org_id = str(org_id)
    return TenantContext(
        org_id=org_id,
        current_school_id=school_id,
        request_id=getattr(request.state, "request_id", None),
    )


Tenant = Annotated[TenantContext, Depends(get_tenant)]


async def get_tenant_db(ctx: Tenant) -> AsyncIterator[AsyncSession]:
    with tenant_scope(ctx):
        async with unit_of_work() as session:
            yield session


TenantDB = Annotated[AsyncSession, Depends(get_tenant_db)]
