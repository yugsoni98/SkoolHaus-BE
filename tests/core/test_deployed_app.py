"""What a live system serves that a developer's copy does, and doesn't."""

from collections.abc import Iterator

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.main import create_app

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


@pytest.fixture
def live_app() -> Iterator[FastAPI]:
    yield create_app(Settings(**LIVE))
    s = get_settings()
    configure_logging(s.log_level, s.log_json)


async def _get(app: FastAPI, path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.get(path)


@pytest.mark.parametrize("path", ["/openapi.json", "/docs"])
async def test_api_description_is_not_served_live(live_app: FastAPI, path: str) -> None:
    assert (await _get(live_app, path)).status_code == 404


async def test_api_description_is_served_to_developers(app: FastAPI) -> None:
    assert (await _get(app, "/openapi.json")).status_code == 200
