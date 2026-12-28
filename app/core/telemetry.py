"""OpenTelemetry and Sentry hooks. Off unless configured; never sends personal data."""

from fastapi import FastAPI

from app.core.config import Settings
from app.core.logging import get_logger

log = get_logger(__name__)


def setup_telemetry(app: FastAPI, settings: Settings) -> None:
    if settings.otel_enabled and settings.otel_exporter_otlp_endpoint:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        from app.core.db.engine import get_engine

        provider = TracerProvider(
            resource=Resource.create({"service.name": "classhive-api", "env": settings.app_env})
        )
        provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=f"{settings.otel_exporter_otlp_endpoint}/v1/traces")
            )
        )
        trace.set_tracer_provider(provider)
        FastAPIInstrumentor.instrument_app(app, excluded_urls="health/live,health/ready")
        SQLAlchemyInstrumentor().instrument(engine=get_engine().sync_engine)
        log.info("telemetry_enabled")
    if settings.sentry_dsn:
        try:
            import sentry_sdk
        except ImportError:
            log.warning("sentry_sdk_not_installed")
            return
        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            send_default_pii=False,
            environment=settings.app_env,
            traces_sample_rate=0.0,
        )
