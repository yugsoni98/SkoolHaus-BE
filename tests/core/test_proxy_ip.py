"""Behind nginx every request comes from the proxy; the client's own address must still be
used for rate limits, audit rows and IP checks, and only a trusted proxy may say what it is."""

import random
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from app.core.config import Settings
from app.core.http.context import request_meta

RESET = "/api/v1/auth/password/reset/request"


def _ip() -> str:
    return f"203.0.113.{random.randint(1, 254)}"


async def _client(app: FastAPI, peer: str) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=(peer, 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def via_proxy(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Requests that reach the API from nginx (a trusted address)."""
    async for c in _client(app, "127.0.0.1"):
        yield c


@pytest.fixture
async def direct(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Requests straight from the internet, not through the proxy."""
    async for c in _client(app, "198.51.100.77"):
        yield c


async def _resets(c: httpx.AsyncClient, xff: str, n: int) -> list[int]:
    out = []
    for i in range(n):
        r = await c.post(
            RESET,
            json={"identifier": f"nobody{i}@example.in"},
            headers={"X-Forwarded-For": xff, "X-Real-IP": xff},
        )
        out.append(r.status_code)
    return out


async def test_two_clients_through_the_proxy_are_counted_apart(
    via_proxy: httpx.AsyncClient,
) -> None:
    first, second = _ip(), _ip()
    while second == first:
        second = _ip()
    codes = await _resets(via_proxy, first, 21)
    assert codes[:20] == [200] * 20
    assert codes[20] == 429
    # Another school's parent behind the same nginx is not locked out by the first.
    assert await _resets(via_proxy, second, 1) == [200]


async def test_spoofed_header_from_outside_is_ignored(direct: httpx.AsyncClient) -> None:
    # A new made-up address on every request doesn't escape the limit: the API counts the
    # caller's real address, since it isn't a trusted proxy.
    codes = []
    for _ in range(21):
        codes += await _resets(direct, _ip(), 1)
    assert codes[20] == 429


async def test_proxy_chain_takes_the_nearest_untrusted_address(app: FastAPI) -> None:
    seen: list[str | None] = []

    @app.get("/test-only/ip")
    async def _peek() -> dict[str, str]:
        seen.append(request_meta().ip)
        return {}

    try:
        async for c in _client(app, "127.0.0.1"):
            # A client that sent its own X-Forwarded-For through the proxy: the proxy adds
            # the real address on the right, and that is the one used.
            await c.get("/test-only/ip", headers={"X-Forwarded-For": "10.6.6.6, 203.0.113.9"})
        async for c in _client(app, "198.51.100.77"):
            await c.get("/test-only/ip", headers={"X-Forwarded-For": "203.0.113.9"})
    finally:
        app.router.routes.pop()
    assert seen == ["203.0.113.9", "198.51.100.77"]


def test_trusting_everyone_is_refused_when_deployed() -> None:
    with pytest.raises(ValidationError, match="FORWARDED_ALLOW_IPS"):
        Settings(
            app_env="production",
            secret_key="q" * 64,
            jwt_private_key_pem="pem",
            otp_sender="disabled",
            platform_ops_ip_allowlist=["203.0.113.0/24"],
            identity_encryption_key="i" * 44,
            totp_encryption_key="t" * 44,
            audit_hash_key="a" * 40,
            forwarded_allow_ips="*",
        )
