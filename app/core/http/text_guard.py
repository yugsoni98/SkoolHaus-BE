"""Refuse text the database can't store before any route sees it.

PostgreSQL can't keep a null character (U+0000) in text or JSON, so a request carrying one
used to reach the database and crash there (a 500). This middleware answers 422 instead for
a null character anywhere in the query string, the path or a JSON body, keys included.

JSON can only carry a null character as the escape \\u0000, so a body is parsed only when
those bytes are in it, and then only to be sure it isn't an escaped backslash followed by
the letters u0000.
"""

import json
from typing import Any
from urllib.parse import unquote_to_bytes

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MESSAGE = "Text can't contain a null character"


def _has_null(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_null(k) or _has_null(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_null(v) for v in value)
    return False


def body_has_null(body: bytes) -> bool:
    if b"\\u0000" not in body:
        return False
    try:
        return _has_null(json.loads(body))
    except ValueError:
        return False  # not JSON: the route's own validation answers


class NullCharacterGuard:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw_path = scope.get("raw_path") or scope.get("path", "").encode()
        if b"\x00" in unquote_to_bytes(scope.get("query_string", b"")) or b"\x00" in (
            unquote_to_bytes(raw_path)
        ):
            await self._refuse(scope, send)
            return
        content_type = dict(scope.get("headers") or []).get(b"content-type", b"")
        if b"json" not in content_type:
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                # The client went away; pass the message on so the app sees it.
                await self.app(scope, _replay([message], receive), send)
                return
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
        body = b"".join(chunks)
        if body_has_null(body):
            await self._refuse(scope, send)
            return
        await self.app(
            scope,
            _replay([{"type": "http.request", "body": body, "more_body": False}], receive),
            send,
        )

    async def _refuse(self, scope: Scope, send: Send) -> None:
        state = scope.get("state") or {}
        payload = json.dumps(
            {
                "error": {
                    "code": "request.invalid",
                    "message": MESSAGE,
                    "details": {"reason": "null_character"},
                    "request_id": state.get("request_id"),
                }
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 422,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})


def _replay(messages: list[Message], receive: Receive) -> Receive:
    pending = list(messages)

    async def _receive() -> Message:
        if pending:
            return pending.pop(0)
        return await receive()

    return _receive
