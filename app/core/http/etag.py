"""ETags for JSON answers to GET. The app sends back the tag it holds in If-None-Match;
when the answer hasn't changed it gets 304 with no body, which saves data on phone plans.
The answer is still built each time, so permissions and freshness are never cached."""

import hashlib

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY = 2 * 1024 * 1024


class ETagMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return
        wanted = Headers(scope=scope).get("if-none-match")
        start: Message | None = None
        chunks: list[bytes] = []
        passthrough = False

        async def wrapped(message: Message) -> None:
            nonlocal start, passthrough
            if passthrough:
                await send(message)
                return
            if message["type"] == "http.response.start":
                headers = Headers(raw=message["headers"])
                ok = (
                    message["status"] == 200
                    and headers.get("content-type", "").startswith("application/json")
                    and "etag" not in headers
                )
                if not ok:
                    passthrough = True
                    await send(message)
                    return
                start = message
                return
            if message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if sum(map(len, chunks)) > MAX_BODY:
                    passthrough = True
                    assert start is not None
                    await send(start)
                    await send(
                        {
                            "type": "http.response.body",
                            "body": b"".join(chunks),
                            "more_body": message.get("more_body", False),
                        }
                    )
                    return
                if message.get("more_body"):
                    return
                body = b"".join(chunks)
                assert start is not None
                tag = 'W/"' + hashlib.sha256(body).hexdigest()[:32] + '"'
                headers = MutableHeaders(raw=start["headers"])
                headers["ETag"] = tag
                headers["Cache-Control"] = "private, no-cache"
                if wanted and tag in [t.strip() for t in wanted.split(",")]:
                    del headers["content-length"]
                    await send({**start, "status": 304, "headers": headers.raw})
                    await send({"type": "http.response.body", "body": b""})
                    return
                await send({**start, "headers": headers.raw})
                await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, wrapped)
