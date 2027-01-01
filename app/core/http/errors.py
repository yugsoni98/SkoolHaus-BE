"""One error shape for every failure: {"error": {code, message, details, request_id}}."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger

log = get_logger(__name__)


class AppError(Exception):
    status_code = 400
    code = "request.bad"
    message = "Bad request"

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message or self.message
        self.code = code or self.code
        self.details = details or {}
        super().__init__(self.message)


class ValidationFailed(AppError):
    status_code = 422
    code = "request.invalid"
    message = "The request is not valid"


class NotAuthenticated(AppError):
    status_code = 401
    code = "auth.required"
    message = "Sign-in required"


class Forbidden(AppError):
    status_code = 403
    code = "access.denied"
    message = "You do not have access to this"


class NotFound(AppError):
    status_code = 404
    code = "record.not_found"
    message = "Not found"


class Conflict(AppError):
    status_code = 409
    code = "record.conflict"
    message = "This conflicts with the current state"


class RateLimited(AppError):
    status_code = 429
    code = "request.rate_limited"
    message = "Too many requests"


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def error_body(
    code: str, message: str, details: dict[str, Any], request: Request
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": _request_id(request),
        }
    }


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        response = JSONResponse(
            error_body(exc.code, exc.message, exc.details, request), status_code=exc.status_code
        )
        if isinstance(exc, RateLimited) and "retry_after" in exc.details:
            response.headers["Retry-After"] = str(exc.details["retry_after"])
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [
            {"loc": [str(p) for p in e.get("loc", ())], "msg": e.get("msg"), "type": e.get("type")}
            for e in exc.errors()
        ]
        return JSONResponse(
            error_body("request.invalid", "The request is not valid", {"fields": fields}, request),
            status_code=422,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "route.not_found", 405: "route.method_not_allowed"}.get(
            exc.status_code, "request.error"
        )
        return JSONResponse(
            error_body(code, str(exc.detail), {}, request), status_code=exc.status_code
        )

    @app.exception_handler(DBAPIError)
    async def _database(request: Request, exc: DBAPIError) -> JSONResponse:
        """A value the database refused (out of range, not a date, a duplicate the route
        didn't check for) is the request's fault, not a server error. Each route should
        check its own input first; this keeps a missed case from becoming a 500, and the
        log line says which route to fix."""
        from app.core.http.middleware import route_template

        if isinstance(exc, IntegrityError):
            status, code, message = (
                409,
                "record.conflict",
                "This conflicts with a record that already exists",
            )
        elif isinstance(exc, DataError):
            status, code, message = 422, "request.invalid", "A value in the request is not valid"
        else:
            return await _unhandled(request, exc)
        log.warning(
            "database_refused_request",
            error_type=type(exc.orig).__name__ if exc.orig is not None else type(exc).__name__,
            route=route_template(request.scope) or request.url.path,
        )
        return JSONResponse(error_body(code, message, {}, request), status_code=status)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        from app.core.http.middleware import route_template
        from app.core.telemetry import report_exception

        log.error(
            "unhandled_error",
            error_type=type(exc).__name__,
            route=route_template(request.scope) or request.url.path,
            exc_info=exc,
        )
        report_exception(exc)
        return JSONResponse(
            error_body("server.error", "Something went wrong", {}, request), status_code=500
        )
