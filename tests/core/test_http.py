import httpx
from fastapi import FastAPI

from app.core.http.errors import Conflict, Forbidden, NotFound, RateLimited, ValidationFailed


async def test_live(client: httpx.AsyncClient) -> None:
    r = await client.get("/health/live")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert r.headers["x-request-id"]
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_ready_reports_checks(client: httpx.AsyncClient) -> None:
    r = await client.get("/health/ready")
    assert r.status_code == 200, r.text
    assert r.json()["checks"]["redis"] == "ok"


async def test_valid_incoming_request_id_is_kept(client: httpx.AsyncClient) -> None:
    r = await client.get("/health/live", headers={"X-Request-Id": "abc12345-req"})
    assert r.headers["x-request-id"] == "abc12345-req"


async def test_unsafe_incoming_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    r = await client.get("/health/live", headers={"X-Request-Id": "<script>"})
    assert r.headers["x-request-id"] != "<script>"


async def test_unknown_route_uses_error_shape(client: httpx.AsyncClient) -> None:
    r = await client.get("/nope")
    body = r.json()
    assert r.status_code == 404
    assert body["error"]["code"] == "route.not_found"
    assert body["error"]["request_id"] == r.headers["x-request-id"]


async def test_error_classes_map_to_status(app: FastAPI, client: httpx.AsyncClient) -> None:
    cases = {
        "/_t/422": (ValidationFailed, 422, "request.invalid"),
        "/_t/403": (Forbidden, 403, "access.denied"),
        "/_t/404": (NotFound, 404, "record.not_found"),
        "/_t/409": (Conflict, 409, "record.conflict"),
        "/_t/429": (RateLimited, 429, "request.rate_limited"),
    }
    for path, (cls, _, _) in cases.items():

        async def raiser(cls: type = cls) -> None:
            raise cls()

        app.add_api_route(path, raiser)
    for path, (_, status, code) in cases.items():
        r = await client.get(path)
        assert r.status_code == status
        assert r.json()["error"]["code"] == code


async def test_unhandled_error_hides_details(app: FastAPI, client: httpx.AsyncClient) -> None:
    async def boom() -> None:
        raise RuntimeError("SELECT secret FROM table")

    app.add_api_route("/_t/500", boom)
    r = await client.get("/_t/500")
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "server.error"
    assert "SELECT" not in r.text


async def test_request_validation_shape(app: FastAPI, client: httpx.AsyncClient) -> None:
    async def needs_int(n: int) -> dict[str, int]:
        return {"n": n}

    app.add_api_route("/_t/validate", needs_int)
    r = await client.get("/_t/validate", params={"n": "x"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["fields"][0]["loc"] == ["query", "n"]
