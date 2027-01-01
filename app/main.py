"""SkoolHaus API entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.core.config import Settings, get_settings
from app.core.db.engine import check_database, check_migrations_at_head
from app.core.http import health, metrics, openapi_statuses
from app.core.http.errors import install_error_handlers
from app.core.http.etag import ETagMiddleware
from app.core.http.middleware import RequestContextMiddleware
from app.core.http.text_guard import NullCharacterGuard
from app.core.logging import configure_logging, get_logger
from app.core.modules.registry import ModuleRegistry, discover
from app.core.redis import check_redis
from app.core.telemetry import setup_telemetry


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    registry = ModuleRegistry(discover(settings.enabled_modules))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        from app.core.db.session import unit_of_work
        from app.core.modules.catalogue import sync_catalogue

        try:
            async with unit_of_work() as session:
                await sync_catalogue(session, registry)
                if "access" in registry.by_key:
                    from app.modules.access.service import sync_permissions

                    await sync_permissions(session, registry)
                    from app.modules.access.service import upgrade_templates

                    await upgrade_templates(session)
                if "platform" in registry.by_key:
                    from app.modules.platform.service import sync_lists

                    await sync_lists(session)
        except Exception as exc:  # the API still serves health checks
            get_logger("startup").error("catalogue_sync_failed", error=type(exc).__name__)
        yield

    app = FastAPI(
        title="SkoolHaus API",
        version="0.1.0",
        lifespan=lifespan,
        # The API's own description is for developers: not served on a live system.
        docs_url=None if settings.is_deployed else "/docs",
        openapi_url=None if settings.is_deployed else "/openapi.json",
        redoc_url=None,
    )
    # Innermost: refuse text the database can't store before any route reads the request.
    app.add_middleware(NullCharacterGuard)
    app.add_middleware(ETagMiddleware)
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
            "X-SkoolHaus-Client",
            "If-None-Match",
        ],
        expose_headers=["X-Request-Id", "ETag", "Content-Disposition"],
    )
    if "audit" in registry.by_key:
        from app.modules.audit.safety_net import AuditSafetyNet

        app.add_middleware(AuditSafetyNet)
    app.add_middleware(RequestContextMiddleware, hsts=settings.is_deployed)
    # Outermost: the client's own address, taken from X-Forwarded-For only when the request
    # came through a trusted proxy, so rate limits, audit rows and IP checks see the person.
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.forwarded_allow_ips)
    install_error_handlers(app)
    health.register_check("database", check_database)
    health.register_check("migrations", check_migrations_at_head)
    health.register_check("redis", check_redis)
    app.include_router(health.router)
    app.include_router(metrics.router)
    app.state.registry = registry
    registry.mount(app)
    from app.core.http.guards import check_routes

    check_routes(app)
    openapi_statuses.install(app)
    setup_telemetry(app, settings)
    return app


app = create_app()
