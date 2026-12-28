from typing import Any

from fastapi import APIRouter, Request

from app.core.http.deps import Tenant, TenantDB
from app.core.http.errors import ValidationFailed
from app.core.modules.catalogue import enabled_for_school
from app.core.modules.registry import ModuleRegistry

router = APIRouter()


def _self() -> Any:
    from app.modules.access.actor import self_only

    return self_only()


def _registry(request: Request) -> ModuleRegistry:
    registry: ModuleRegistry = request.app.state.registry
    return registry


@router.get("/modules")
async def module_catalogue(request: Request) -> dict[str, list[dict[str, Any]]]:
    return {
        "items": [
            {
                "key": m.key,
                "name": m.name,
                "version": m.version,
                "kind": m.kind,
                "depends_on": list(m.depends_on),
                "permissions": [p.code for p in m.permissions],
            }
            for m in _registry(request).manifests
        ]
    }


@router.get("/modules/enabled", dependencies=[_self()])
async def modules_enabled(
    request: Request, ctx: Tenant, db: TenantDB
) -> dict[str, list[dict[str, Any]]]:
    if ctx.current_school_id is None:
        raise ValidationFailed("X-School-Id is required")
    return {"items": await enabled_for_school(db, _registry(request), ctx.current_school_id)}
