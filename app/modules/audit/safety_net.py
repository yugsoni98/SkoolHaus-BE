"""The audit safety net: a write or a download by a signed-in school user that wrote no audit
row of its own still leaves one.

Routes should audit what they do with a clear action name and the values that changed; this
only catches the ones that don't, so nothing a school user changes or takes away goes
unrecorded. The row is written after the response, in its own transaction.
"""

import uuid
from typing import Any
from urllib.parse import parse_qsl

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.db.session import unit_of_work
from app.core.http.context import end_audit_mark, start_audit_mark
from app.core.logging import get_logger
from app.modules.audit.writer import audit

log = get_logger("audit")
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _is_file(headers: list[tuple[bytes, bytes]]) -> bool:
    """A file to save or open: Content-Disposition attachment, or inline with a file name
    (PDFs that open in the browser)."""
    for k, v in headers:
        if k.lower() == b"content-disposition":
            value = v.decode("latin-1").strip().lower()
            return value.startswith("attachment") or "filename=" in value
    return False


def _path_ids(params: dict[str, Any]) -> tuple[dict[str, str], str | None, str | None]:
    """Path parameters as strings, and the last id-like one as the row's target."""
    ids = {k: str(v)[:80] for k, v in params.items()}
    target_type = target_id = None
    for k, v in params.items():
        if isinstance(v, uuid.UUID) or k.endswith("_id") or k == "id":
            target_type = k.removesuffix("_id") or "record"
            target_id = str(v)[:64]
    return ids, target_type, target_id


def _template(path: str, params: dict[str, Any]) -> str:
    """The route as written, /api/v1/exams/sheets/{sheet_id}/download, from the real path."""
    by_value = {str(v): k for k, v in params.items()}
    return "/".join(f"{{{by_value[p]}}}" if p in by_value else p for p in path.split("/"))


def _file_name(headers: list[tuple[bytes, bytes]]) -> str | None:
    for k, v in headers:
        if k.lower() == b"content-disposition":
            raw = v.decode("latin-1")
            if "filename=" in raw:
                return raw.split("filename=", 1)[1].split(";", 1)[0].strip().strip('"')[:120]
    return None


class AuditSafetyNet:
    """Pure ASGI middleware, so it sees the final status and headers and runs after the
    endpoint's own transaction has finished."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started: dict[str, Any] = {}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                started["status"] = message["status"]
                started["headers"] = list(message.get("headers", []))
            await send(message)

        scope.setdefault("state", {})  # one dict shared with the endpoint's Request
        mark, token = start_audit_mark()
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            end_audit_mark(token)
        if mark.written or not started or started["status"] >= 400:
            return
        headers = started["headers"]
        download = _is_file(headers)
        if not download and scope["method"] not in WRITE_METHODS:
            return
        actor = scope.get("state", {}).get("actor")
        if actor is None:  # not signed in, or the SkoolHaus team's own routes
            return
        params = scope.get("path_params") or {}
        template = _template(scope.get("path", ""), params)
        ids, target_type, target_id = _path_ids(params)
        changes: dict[str, Any] = {
            "route": template,
            "method": scope["method"],
            "status": started["status"],
        }
        if ids:
            changes["ids"] = ids
        if download:
            changes["file"] = _file_name(headers)
            query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1")))
            if query:
                changes["query"] = {k[:40]: v[:100] for k, v in list(query.items())[:20]}
        try:
            async with unit_of_work() as db:
                await audit(
                    db,
                    "api.download" if download else "api.write",
                    org_id=actor.org_id,
                    target_type=target_type,
                    target_id=target_id,
                    changes=changes,
                    actor_account_id=actor.account_id,
                    actor_kind=actor.kind,
                    impersonated_by=actor.impersonated_by,
                    school_id=actor.current_school_id,
                )
        except Exception as exc:  # the response has gone; record the miss loudly instead
            log.error("audit_safety_net_failed", route=template, error=type(exc).__name__)
