"""Liveness and readiness checks, outside /api/v1 and without auth."""

import asyncio
from collections.abc import Awaitable, Callable

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter(tags=["health"])
ReadinessCheck = Callable[[], Awaitable[None]]
_checks: dict[str, ReadinessCheck] = {}


def register_check(name: str, check: ReadinessCheck) -> None:
    _checks[name] = check


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
async def ready() -> JSONResponse:
    results: dict[str, str] = {}
    healthy = True
    for name, check in _checks.items():
        try:
            await asyncio.wait_for(check(), timeout=1.0)
            results[name] = "ok"
        except Exception as exc:
            healthy = False
            results[name] = f"fail: {type(exc).__name__}"
    return JSONResponse(
        {"status": "ok" if healthy else "fail", "checks": results},
        status_code=200 if healthy else 503,
    )
