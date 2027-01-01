"""The API description lists the refusals each operation can answer with.

FastAPI lists only the success status and 422, so a client built from the description
didn't know that nearly every operation can also answer 404 (a record outside what the
person may see looks the same as a missing one) and 409 (a change that conflicts with the
current state), that guarded ones answer 401 and 403, and that some answer 202 when the
work is queued as a background job. This adds them, all in the one error shape.
"""

import inspect
import re
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute

ERROR_REF = {"$ref": "#/components/schemas/ErrorBody"}
ERROR_SCHEMA = {
    "title": "ErrorBody",
    "type": "object",
    "properties": {
        "error": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "details": {"type": "object"},
                "request_id": {"type": ["string", "null"]},
            },
            "required": ["code", "message", "details"],
        }
    },
    "required": ["error"],
}
JOB_SCHEMA = {
    "type": "object",
    "properties": {"job": {"type": "object"}},
    "required": ["job"],
}
REFUSALS = {
    "401": "Sign-in required",
    "403": "Not allowed for this person or school",
    "404": "Not found, or outside what this person may see",
    "409": "Conflicts with the current state",
}


def _guarded(route: APIRoute) -> bool:
    return any(
        getattr(d.call, "__skoolhaus_guard__", False) for d in route.dependant.dependencies
    ) or any(getattr(d.dependency, "__skoolhaus_guard__", False) for d in route.dependencies)


_QUEUES = ("job_actor.start(", "jobs.accepted(")


def _source(fn: Any) -> str:
    try:
        return inspect.getsource(fn)
    except (OSError, TypeError):
        return ""


def _may_queue(route: APIRoute) -> bool:
    """The route queues a job itself, or through a helper of its own module."""
    source = _source(route.endpoint)
    if any(q in source for q in _QUEUES):
        return True
    module = inspect.getmodule(route.endpoint)
    for name in set(re.findall(r"await (_\w+)\(", source)):
        helper = getattr(module, name, None)
        if callable(helper) and any(q in _source(helper) for q in _QUEUES):
            return True
    return False


def _routes(routes: list[Any]) -> list[APIRoute]:
    """Every API route, including those of included routers (kept as they were declared,
    with paths relative to their router)."""
    out: list[APIRoute] = []
    for r in routes:
        if isinstance(r, APIRoute):
            out.append(r)
        elif hasattr(r, "original_router"):
            out.extend(_routes(r.original_router.routes))
    return out


def _route_for(routes: list[APIRoute], path: str, method: str, op_id: str) -> APIRoute | None:
    for r in routes:
        if (
            method.upper() in (r.methods or ())
            and path.endswith(r.path_format)
            and op_id.startswith(f"{r.name}_")
        ):
            return r
    return None


def _error(code: str) -> dict[str, Any]:
    return {
        "description": REFUSALS[code],
        "content": {"application/json": {"schema": ERROR_REF}},
    }


def install(app: FastAPI) -> None:
    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
        schema.setdefault("components", {}).setdefault("schemas", {})["ErrorBody"] = ERROR_SCHEMA
        routes = _routes(app.routes)
        for path, ops in schema.get("paths", {}).items():
            for method, op in ops.items():
                route = _route_for(routes, path, method, op.get("operationId", ""))
                responses = op.setdefault("responses", {})
                for code in ("404", "409"):
                    responses.setdefault(code, _error(code))
                if route is not None and _guarded(route):
                    for code in ("401", "403"):
                        responses.setdefault(code, _error(code))
                if route is not None and _may_queue(route):
                    responses.setdefault(
                        "202",
                        {
                            "description": "Queued as a background job; follow the job",
                            "content": {"application/json": {"schema": JOB_SCHEMA}},
                        },
                    )
        app.openapi_schema = schema
        return schema

    app.openapi = openapi  # type: ignore[method-assign]
