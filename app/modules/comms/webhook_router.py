"""Delivery receipts from WhatsApp (Cloud API format; the fake sends the same shape).

GET answers Meta's subscription check with the challenge when the verify token matches.
POST is signed: X-Hub-Signature-256 is sha256= and the HMAC-SHA256 of the raw body under
the app secret. An unsigned or wrongly signed call gets 401 and changes nothing."""

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from app.core import ratelimit
from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.errors import NotAuthenticated, NotFound
from app.modules.comms import sender
from app.modules.comms.models import CommsProvider, Message
from app.modules.comms.settings import CommsSettings
from app.modules.platform import settings_store

router = APIRouter()
ORDER = {"queued": 0, "held": 0, "sent": 1, "delivered": 2, "read": 3}


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def _providers(db: Any, org_id: uuid.UUID) -> list[CommsProvider]:
    await apply_tenant(db, org_id)
    rows = await db.execute(
        select(CommsProvider).where(
            CommsProvider.channel == "whatsapp", CommsProvider.active.is_(True)
        )
    )
    return list(rows.scalars())


@router.get("/whatsapp/{org_id}")
async def verify(org_id: uuid.UUID, request: Request) -> PlainTextResponse:
    q = request.query_params
    if q.get("hub.mode") != "subscribe":
        raise NotFound(code="record.not_found")
    async with unit_of_work() as db:
        for p in await _providers(db, org_id):
            token = str(sender.secret_of(p).get("verify_token", ""))
            if token and hmac.compare_digest(token, q.get("hub.verify_token", "")):
                return PlainTextResponse(q.get("hub.challenge", ""))
    raise NotFound(code="record.not_found")


@router.post("/whatsapp/{org_id}")
async def receipts(org_id: uuid.UUID, request: Request) -> dict[str, int]:
    await ratelimit.hit(f"rl:comms_hook:{org_id}", 1200, 60)
    raw = (await request.body())[: 512 * 1024]
    signature = request.headers.get("X-Hub-Signature-256", "")
    registry = request.app.state.registry
    with tenant_scope(TenantContext(org_id=org_id)):
        async with unit_of_work() as db:
            ok = False
            for p in await _providers(db, org_id):
                secret = str(sender.secret_of(p).get("app_secret", ""))
                if secret and hmac.compare_digest(sign(secret, raw), signature):
                    ok = True
                    break
            if not ok:
                raise NotAuthenticated("Bad signature", code="comms.webhook_signature")
            try:
                body = json.loads(raw)
            except ValueError:
                return {"updated": 0}
            updated = 0
            for entry in body.get("entry", []):
                for change in entry.get("changes", []):
                    for st in change.get("value", {}).get("statuses", []):
                        updated += await _status(db, st, registry, org_id)
            return {"updated": updated}


async def _status(db: Any, st: dict[str, Any], registry: Any, org_id: uuid.UUID) -> int:
    m = (
        await db.execute(
            select(Message).where(
                Message.channel == "whatsapp", Message.provider_id == str(st.get("id", ""))
            )
        )
    ).scalar_one_or_none()
    if m is None:
        return 0
    status = str(st.get("status", ""))
    at = datetime.fromtimestamp(
        int(st.get("timestamp", 0) or 0) or datetime.now(UTC).timestamp(), UTC
    )
    if status == "failed":
        if m.status in ("sent", "queued"):
            m.status = "failed"
            errors = st.get("errors") or [{}]
            m.reason = str(errors[0].get("title") or errors[0].get("code") or "failed")[:120]
            s: CommsSettings = await settings_store.read(db, registry, org_id, m.school_id, "comms")
            await sender.fallback(db, m, s)
        return 1
    if status not in ("sent", "delivered", "read"):
        return 0
    if status == "delivered":
        m.delivered_at = m.delivered_at or at
    if status == "read":
        m.read_at = m.read_at or at
        m.delivered_at = m.delivered_at or at
    if ORDER.get(status, 0) > ORDER.get(m.status, 0):
        m.status = status
    return 1
