"""ClassHive API entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.core.config import Settings, get_settings
from app.core.db.engine import check_database, check_migrations_at_head
from app.core.http import health
from app.core.http.errors import install_error_handlers
from app.core.http.middleware import RequestContextMiddleware
from app.core.logging import configure_logging
from app.core.redis import check_redis


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield

    app = FastAPI(
        title="ClassHive API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.app_env == "production" else "/docs",
        redoc_url=None,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=settings.cors_allow_credentials,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-Request-Id",
            "X-School-Id",
        ],
        expose_headers=["X-Request-Id"],
    )
    app.add_middleware(RequestContextMiddleware, hsts=settings.is_deployed)
    install_error_handlers(app)
    health.register_check("database", check_database)
    health.register_check("migrations", check_migrations_at_head)
    health.register_check("redis", check_redis)
    app.include_router(health.router)
    return app


app = create_app()
