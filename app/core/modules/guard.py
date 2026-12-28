"""A switchable module's routes answer 404 module.not_enabled until the school turns it on."""

from typing import Any

from fastapi import Depends
from sqlalchemy import text

from app.core.http.deps import Tenant, TenantDB
from app.core.http.errors import NotFound, ValidationFailed


def require_module(key: str) -> Any:
    async def _check(ctx: Tenant, db: TenantDB) -> None:
        if ctx.current_school_id is None:
            raise ValidationFailed("X-School-Id is required for this module")
        enabled = (
            await db.execute(
                text("SELECT enabled FROM school_module WHERE school_id = :s AND module_key = :k"),
                {"s": ctx.current_school_id, "k": key},
            )
        ).scalar_one_or_none()
        if not enabled:
            raise NotFound(f"The {key} module is not switched on", code="module.not_enabled")

    return Depends(_check)
