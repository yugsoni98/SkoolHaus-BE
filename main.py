"""
main.py — ClassHive FastAPI Application Entry Point

Architecture notes:
- JWT-based authentication (no per-request DB token lookup)
- All API handlers are async
- Centralized DB session via core.database
- Module-based router structure with consistent /prefix/action URL pattern
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.openapi.utils import get_openapi

from auth.api import router as auth_router
from institute.api import institute_router
from subject.api import subject_router
from users.api import router as users_router
from academic_year.api import router as academic_year_router
from course.api import course_router
from core.exceptions import (
    NotFoundException, ValidationException, ForbiddenException,
    UnauthorizedException, ConflictException, InternalServerException,
)

app = FastAPI(title="ClassHive API", version="1.0.0")

# ─── Middleware ───────────────────────────────────────────────────────────────

app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],        # Restrict to your frontend origin(s) in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Exception Handlers ───────────────────────────────────────────────────────

@app.exception_handler(NotFoundException)
async def not_found_handler(request: Request, exc: NotFoundException):
    return JSONResponse(status_code=404, content={"detail": exc.detail})

@app.exception_handler(ValidationException)
async def validation_handler(request: Request, exc: ValidationException):
    return JSONResponse(status_code=400, content={"detail": exc.detail})

@app.exception_handler(ForbiddenException)
async def forbidden_handler(request: Request, exc: ForbiddenException):
    return JSONResponse(status_code=403, content={"detail": exc.detail})

@app.exception_handler(UnauthorizedException)
async def unauthorized_handler(request: Request, exc: UnauthorizedException):
    return JSONResponse(
        status_code=401,
        content={"detail": exc.detail},
        headers={"WWW-Authenticate": "Bearer"},
    )

@app.exception_handler(ConflictException)
async def conflict_handler(request: Request, exc: ConflictException):
    return JSONResponse(status_code=409, content={"detail": exc.detail})

@app.exception_handler(InternalServerException)
async def internal_server_handler(request: Request, exc: InternalServerException):
    return JSONResponse(status_code=500, content={"detail": exc.detail})

# ─── Routers ──────────────────────────────────────────────────────────────────

app.include_router(auth_router, prefix="/auth", tags=["Authentication"])
app.include_router(institute_router, prefix="/institute", tags=["Institute"])
app.include_router(academic_year_router, prefix="/academic_year", tags=["Academic Year"])
app.include_router(course_router, prefix="/course", tags=["Course"])
app.include_router(subject_router, prefix="/subject", tags=["Subject"])
app.include_router(users_router, prefix="/users", tags=["Users"])

# ─── Custom OpenAPI (JWT Bearer) ──────────────────────────────────────────────

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title="ClassHive API",
        version="1.0.0",
        description="Backend API for ClassHive — a multi-institute educational management system.",
        routes=app.routes,
    )
    schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }
    }
    for path in schema["paths"].values():
        for method in path.values():
            method.setdefault("security", []).append({"BearerAuth": []})
    app.openapi_schema = schema
    return app.openapi_schema

app.openapi = custom_openapi
