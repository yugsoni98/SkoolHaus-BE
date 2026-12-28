"""Base repository that adds the tenant filter to every query and every insert."""

import uuid
from collections.abc import Sequence
from typing import Any, cast

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.base import Base
from app.core.db.tenant import current_tenant


class TenantRepository[M: Base]:
    model: type[M]
    tenant_column: str = "org_id"

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _scoped(self, stmt: Select[Any]) -> Select[Any]:
        ctx = current_tenant()
        stmt = stmt.where(getattr(self.model, self.tenant_column) == ctx.org_id)
        if hasattr(self.model, "school_id") and ctx.school_ids:
            stmt = stmt.where(self.model.school_id.in_(ctx.school_ids))  # type: ignore[attr-defined]
        return stmt

    def query(self) -> Select[Any]:
        return self._scoped(select(self.model))

    async def get(self, id_: uuid.UUID) -> M | None:
        stmt = self.query().where(self.model.id == id_)  # type: ignore[attr-defined]
        return cast(M | None, (await self.session.execute(stmt)).scalar_one_or_none())

    async def list(self, *where: Any, limit: int = 50) -> Sequence[M]:
        stmt = self.query().where(*where).limit(limit)
        return cast(Sequence[M], (await self.session.execute(stmt)).scalars().all())

    async def add(self, obj: M) -> M:
        ctx = current_tenant()
        setattr(obj, self.tenant_column, ctx.org_id)
        self.session.add(obj)
        await self.session.flush()
        return obj
