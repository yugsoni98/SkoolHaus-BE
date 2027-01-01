"""Errors reach Sentry without personal data and the log with their traceback; request
counts and latency are on /metrics, which a live system keeps private."""

from collections.abc import Iterator
from typing import Any, ClassVar

import httpx
import pytest
import sentry_sdk
from fastapi import FastAPI, Request
from sentry_sdk.transport import Transport

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.telemetry import init_sentry, report_error


class CaptureTransport(Transport):
    events: ClassVar[list[dict[str, Any]]] = []

    def capture_envelope(self, envelope: Any) -> None:
        for item in envelope.items:
            payload = item.payload.json
            if payload and item.type == "event":
                self.events.append(payload)


@pytest.fixture
def sentry_events() -> Iterator[list[dict[str, Any]]]:
    CaptureTransport.events.clear()
    on = init_sentry(
        Settings(app_env="test", sentry_dsn="https://public@sentry.example.invalid/1"),
        "api",
        transport=CaptureTransport,
    )
    assert on
    yield CaptureTransport.events
    sentry_sdk.get_client().close()
    sentry_sdk.init(dsn=None)


def test_no_dsn_means_no_sentry() -> None:
    assert init_sentry(Settings(app_env="test", sentry_dsn=""), "api") is False


async def test_crash_reaches_sentry_without_personal_data(
    app: FastAPI, client: httpx.AsyncClient, sentry_events: list[dict[str, Any]]
) -> None:
    async def crash(request: Request) -> None:
        await request.body()
        raise RuntimeError("fee journal did not balance")

    app.add_api_route("/_t/crash/{student_id}", crash, methods=["POST"])
    try:
        r = await client.post(
            "/_t/crash/0192c0de?token=file-ticket-123",
            json={"aadhaar": "999911112222", "name": "Asha Verma"},
            headers={"Authorization": "Bearer secret-jwt", "Cookie": "sh_refresh=refresh-abc"},
        )
    finally:
        app.router.routes.pop()
    assert r.status_code == 500
    sentry_sdk.flush()
    assert len(sentry_events) == 1
    event = sentry_events[0]
    assert "fee journal did not balance" in str(event)
    # The source lines around each frame are this test's own code; everything else counts.
    frames = event["exception"]["values"][0]["stacktrace"]["frames"]
    assert all("vars" not in f for f in frames)
    for f in frames:
        for k in ("pre_context", "context_line", "post_context"):
            f.pop(k, None)
    text = str(event)
    for secret in ("999911112222", "Asha Verma", "secret-jwt", "refresh-abc", "file-ticket"):
        assert secret not in text
    request = event.get("request", {})
    assert "data" not in request
    assert "cookies" not in request
    assert "authorization" not in {k.lower() for k in request.get("headers", {})}


def test_alerts_go_to_sentry_when_on(sentry_events: list[dict[str, Any]]) -> None:
    report_error("dead letter", task="comms.send")
    sentry_sdk.flush()
    assert sentry_events[0]["message"] == "dead letter" or "dead letter" in str(sentry_events[0])
    assert sentry_events[0]["tags"]["task"] == "comms.send"


@pytest.fixture
def json_logs() -> Iterator[None]:
    """Set up before capsys and put back after it, so the log never keeps a closed file."""
    yield
    s = get_settings()
    configure_logging(s.log_level, s.log_json)


@pytest.mark.usefixtures("json_logs")
async def test_crash_is_logged_with_its_traceback(
    app: FastAPI, client: httpx.AsyncClient, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO", json=True)

    async def crash() -> None:
        raise KeyError("missing_instalment")

    app.add_api_route("/_t/crash-log", crash)
    try:
        r = await client.get("/_t/crash-log")
    finally:
        app.router.routes.pop()
    assert r.status_code == 500
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if "unhandled_error" in ln)
    assert "Traceback" in line
    assert "missing_instalment" in line
    assert "/_t/crash-log" in line


async def test_metrics_count_by_route_and_status(client: httpx.AsyncClient) -> None:
    for _ in range(3):
        await client.get("/api/v1/system/modules")
    await client.get("/api/v1/no/such/route/123")
    r = await client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    line = next(
        ln
        for ln in body.splitlines()
        if ln.startswith("skoolhaus_http_requests_total")
        and 'route="/api/v1/system/modules"' in ln
        and 'status="200"' in ln
    )
    assert int(line.rsplit(" ", 1)[1]) >= 3
    assert 'route="unmatched"' in body
    assert "/no/such/route/123" not in body
    assert (
        'skoolhaus_http_request_duration_seconds_bucket{method="GET",'
        'route="/api/v1/system/modules",le="+Inf"}' in body
    )
    assert "skoolhaus_http_request_duration_seconds_sum" in body


LIVE = {
    "app_env": "production",
    "secret_key": "q" * 64,
    "jwt_private_key_pem": "pem",
    "otp_sender": "disabled",
    "platform_ops_ip_allowlist": ["203.0.113.0/24"],
    "identity_encryption_key": "i" * 44,
    "totp_encryption_key": "t" * 44,
    "audit_hash_key": "a" * 40,
}


@pytest.mark.parametrize(
    ("peer", "auth", "allow", "token", "status"),
    [
        ("198.51.100.9", None, [], "", 404),  # nothing set up: never public
        ("198.51.100.9", "Bearer wrong", [], "scrape-token-1234567890", 404),
        ("198.51.100.9", "Bearer scrape-token-1234567890", [], "scrape-token-1234567890", 200),
        ("10.20.0.5", None, ["10.20.0.0/16"], "", 200),  # the monitoring network
        ("198.51.100.9", None, ["10.20.0.0/16"], "", 404),
    ],
)
async def test_metrics_private_on_a_live_system(
    monkeypatch: pytest.MonkeyPatch,
    app: FastAPI,
    peer: str,
    auth: str | None,
    allow: list[str],
    token: str,
    status: int,
) -> None:
    live = Settings(**LIVE, metrics_token=token, metrics_allow_ips=allow)
    monkeypatch.setattr("app.core.http.metrics.get_settings", lambda: live)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=(peer, 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/metrics", headers={"Authorization": auth} if auth else {})
    assert r.status_code == status
    if status == 404:
        assert "skoolhaus_http" not in r.text
