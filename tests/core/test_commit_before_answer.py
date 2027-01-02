"""A route's changes are committed before its answer is sent, so the next request sees
them (QA suite: a structure approved a moment ago was once not found, and invoices were
once generated for nobody right after approval)."""

from typing import Any

import pytest
from fastapi import FastAPI

from app.core.http import deps
from tests.access_helpers import make_org_setup
from tests.identity_helpers import token_for


async def test_the_unit_of_work_ends_before_the_answer_starts(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = await make_org_setup()
    token = await token_for(setup.org_id, setup.owner_id)
    events: list[str] = []
    real = deps.unit_of_work

    class Tracked:
        def __init__(self) -> None:
            self.cm = real()

        async def __aenter__(self) -> Any:
            return await self.cm.__aenter__()

        async def __aexit__(self, *exc: Any) -> Any:
            out = await self.cm.__aexit__(*exc)
            events.append("committed")
            return out

    monkeypatch.setattr(deps, "unit_of_work", Tracked)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/v1/academic/years",
        "raw_path": b"/api/v1/academic/years",
        "query_string": f"school_id={setup.jaipur}".encode(),
        "headers": [(b"authorization", f"Bearer {token}".encode()), (b"host", b"test")],
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            events.append(f"answered {message['status']}")

    await app(scope, receive, send)
    assert events, events
    assert events[-1].startswith("answered"), events
    assert "committed" in events, events
    assert events.index("committed") < len(events) - 1, events
