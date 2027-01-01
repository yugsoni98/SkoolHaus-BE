"""OpenTelemetry and Sentry hooks. Off unless configured; never sends personal data."""

from typing import Any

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
            resource=Resource.create({"service.name": "skoolhaus-api", "env": settings.app_env})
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
    init_sentry(settings, "api")


# What a Sentry event may carry: the error, where it happened and the route. Never a
# request body, cookie, Authorization or other header beyond these, a query string (file
# links carry tickets there), a user, or local variables (they hold pupils' data).
_HEADERS_KEPT = ("user-agent", "content-type", "x-request-id", "x-school-id")


def scrub_event(event: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    request = event.get("request")
    if isinstance(request, dict):
        for k in ("data", "cookies", "query_string", "env"):
            request.pop(k, None)
        headers = request.get("headers")
        if isinstance(headers, dict):
            request["headers"] = {k: v for k, v in headers.items() if k.lower() in _HEADERS_KEPT}
        url = request.get("url")
        if isinstance(url, str):
            request["url"] = url.split("?", 1)[0]
    event.pop("user", None)
    for exc in (event.get("exception") or {}).get("values") or []:
        for frame in (exc.get("stacktrace") or {}).get("frames") or []:
            frame.pop("vars", None)
    return event


def init_sentry(settings: Settings, component: str, **extra: Any) -> bool:
    """Error tracking, only when SENTRY_DSN is set. Returns whether it is on."""
    if not settings.sentry_dsn:
        return False
    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env,
        server_name=component,
        traces_sample_rate=0.0,
        max_request_body_size="never",
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "allowlist", "terms": list(_HEADERS_KEPT)}},
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "stack_frame_variables": False,
            "database_query_data": False,
            "queues": False,
        },
        before_send=scrub_event,  # type: ignore[arg-type]
        integrations=[StarletteIntegration(), FastApiIntegration(), CeleryIntegration()],
        **extra,
    )
    sentry_sdk.set_tag("component", component)
    log.info("sentry_enabled", component=component)
    return True


def sentry_on() -> bool:
    try:
        import sentry_sdk
    except ImportError:  # pragma: no cover
        return False
    return sentry_sdk.get_client().is_active()


def report_error(message: str, **tags: str) -> None:
    """An alert that is not an exception (a dead letter, a broken audit chain)."""
    if not sentry_on():
        return
    import sentry_sdk

    with sentry_sdk.new_scope() as scope:
        for k, v in tags.items():
            scope.set_tag(k, v)
        sentry_sdk.capture_message(message, level="error")


def report_exception(exc: BaseException) -> None:
    if sentry_on():
        import sentry_sdk

        sentry_sdk.capture_exception(exc)
