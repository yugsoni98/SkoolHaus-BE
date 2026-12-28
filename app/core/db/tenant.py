"""Tenant context for a request or job, and the transaction-local Postgres setting."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class TenantContext:
    org_id: uuid.UUID
    school_ids: tuple[uuid.UUID, ...] = ()
    user_id: uuid.UUID | None = None
    request_id: str | None = None
    current_school_id: uuid.UUID | None = field(default=None)


_current: ContextVar[TenantContext | None] = ContextVar("tenant_context", default=None)


class NoTenantContext(RuntimeError):
    """Raised when tenant-owned data is touched without a tenant context."""


def current_tenant() -> TenantContext:
    ctx = _current.get()
    if ctx is None:
        raise NoTenantContext("no tenant context is set")
    return ctx


def maybe_tenant() -> TenantContext | None:
    return _current.get()


@contextmanager
def tenant_scope(ctx: TenantContext) -> Iterator[TenantContext]:
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)


async def apply_tenant(session: AsyncSession, org_id: uuid.UUID | None) -> None:
    """Set app.org_id for the current transaction only (the SET LOCAL form)."""
    await session.execute(
        text("SELECT set_config('app.org_id', :org, true)"),
        {"org": str(org_id) if org_id else ""},
    )
