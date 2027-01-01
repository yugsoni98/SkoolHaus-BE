"""Request counts and latency by route and status, in the Prometheus text format.

Counts are kept in Redis, so every API process and server adds to the same numbers and
one scrape sees them all. Routes are the route's pattern (/api/v1/students/{student_id}),
never the address itself, so no id or name ends up in a metric. A failure to count never
fails the request.

/metrics is open on a developer's machine. On a live system it answers only with
METRICS_TOKEN as a bearer token, or to an address in METRICS_ALLOW_IPS; to anyone else
it is not there at all.
"""

import hmac
import ipaddress
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from app.core.config import get_settings
from app.core.http.errors import error_body
from app.core.logging import get_logger
from app.core.redis import get_redis

log = get_logger(__name__)
router = APIRouter(tags=["metrics"])

BUCKETS = (0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)
KEY_COUNT = "metrics:http:count"
KEY_BUCKET = "metrics:http:bucket"
KEY_SUM = "metrics:http:sum"
SKIPPED = ("/health/live", "/health/ready", "/metrics")
_SEP = "\x1f"


async def observe(method: str, route: str, status: int, seconds: float) -> None:
    if route in SKIPPED:
        return
    series = _SEP.join((method, route))
    try:
        pipe = get_redis().pipeline(transaction=False)
        pipe.hincrby(KEY_COUNT, _SEP.join((method, route, str(status))), 1)
        for le in BUCKETS:
            if seconds <= le:
                pipe.hincrby(KEY_BUCKET, _SEP.join((method, route, str(le))), 1)
        pipe.hincrby(KEY_BUCKET, _SEP.join((method, route, "+Inf")), 1)
        pipe.hincrbyfloat(KEY_SUM, series, seconds)
        await pipe.execute()
    except Exception as exc:
        log.warning("metrics_not_counted", error=type(exc).__name__)


def _label(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _decode(v: bytes | str) -> str:
    return v.decode() if isinstance(v, bytes) else v


async def render() -> str:
    r = get_redis()
    counts = {_decode(k): _decode(v) for k, v in (await r.hgetall(KEY_COUNT)).items()}
    buckets = {_decode(k): _decode(v) for k, v in (await r.hgetall(KEY_BUCKET)).items()}
    sums = {_decode(k): _decode(v) for k, v in (await r.hgetall(KEY_SUM)).items()}
    lines = [
        "# HELP skoolhaus_http_requests_total Requests answered, by route and status.",
        "# TYPE skoolhaus_http_requests_total counter",
    ]
    for key, n in sorted((k, int(v)) for k, v in counts.items()):
        method, route, status = key.split(_SEP)
        lines.append(
            f'skoolhaus_http_requests_total{{method="{method}",route="{_label(route)}",'
            f'status="{status}"}} {n}'
        )
    lines += [
        "# HELP skoolhaus_http_request_duration_seconds Time to answer, by route.",
        "# TYPE skoolhaus_http_request_duration_seconds histogram",
    ]
    by_series: dict[tuple[str, str], dict[str, int]] = {}
    for k, v in buckets.items():
        method, route, le = k.split(_SEP)
        by_series.setdefault((method, route), {})[le] = int(v)
    order = [str(b) for b in BUCKETS] + ["+Inf"]
    for (method, route), les in sorted(by_series.items()):
        labels = f'method="{method}",route="{_label(route)}"'
        for le in order:
            lines.append(
                f'skoolhaus_http_request_duration_seconds_bucket{{{labels},le="{le}"}} '
                f"{les.get(le, 0)}"
            )
        total = float(sums.get(_SEP.join((method, route)), "0"))
        lines.append(f"skoolhaus_http_request_duration_seconds_sum{{{labels}}} {total:.6f}")
        lines.append(
            f"skoolhaus_http_request_duration_seconds_count{{{labels}}} {les.get('+Inf', 0)}"
        )
    return "\n".join(lines) + "\n"


def allowed(request: Request) -> bool:
    s = get_settings()
    if not s.is_deployed:
        return True
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if (
        s.metrics_token
        and scheme.lower() == "bearer"
        and hmac.compare_digest(token.encode(), s.metrics_token.encode())
    ):
        return True
    host = request.client.host if request.client else None
    if not host or not s.metrics_allow_ips:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in ipaddress.ip_network(n, strict=False) for n in s.metrics_allow_ips)


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> Response:
    if not allowed(request):
        return JSONResponse(
            error_body("route.not_found", "Not Found", {}, request), status_code=404
        )
    started = time.perf_counter()
    body = await render()
    body += (
        "# HELP skoolhaus_metrics_render_seconds Time to write this page.\n"
        "# TYPE skoolhaus_metrics_render_seconds gauge\n"
        f"skoolhaus_metrics_render_seconds {time.perf_counter() - started:.6f}\n"
    )
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4")
