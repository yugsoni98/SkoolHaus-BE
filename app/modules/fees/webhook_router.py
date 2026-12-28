"""POST /api/v1/fees/webhooks/{provider}/{org_id}: the gateway tells us a payment happened.
Public, so the body's HMAC signature is the only proof; an unsigned or wrongly signed call
gets 401 and changes nothing. Each event id is taken once."""

import uuid

from fastapi import APIRouter, Request

from app.core import ratelimit
from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.http.errors import NotFound
from app.modules.fees import gateway, online
from app.modules.fees.settings import FeesSettings
from app.modules.platform import settings_store

router = APIRouter()
MAX_BODY = 256 * 1024


@router.post("/{provider}/{org_id}")
async def webhook(provider: str, org_id: uuid.UUID, request: Request) -> dict[str, str]:
    if provider not in gateway.ADAPTERS:
        raise NotFound(code="record.not_found")
    await ratelimit.hit(f"rl:webhook:{org_id}", 600, 60)
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise NotFound(code="record.not_found")
    registry = request.app.state.registry
    with tenant_scope(TenantContext(org_id=org_id)):
        async with unit_of_work() as db:
            await apply_tenant(db, org_id)

            async def settings_for(school_id: uuid.UUID) -> FeesSettings:
                s: FeesSettings = await settings_store.read(db, registry, org_id, school_id, "fees")
                return s

            return await online.receive(
                db,
                provider,
                raw,
                request.headers.get("X-Razorpay-Signature"),
                request.headers.get("X-Razorpay-Event-Id"),
                settings_for,
            )
