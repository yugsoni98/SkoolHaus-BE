"""/api/v1/me: notices that reached me, reading and acknowledging them, and my app's
push token."""

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.crypto import encrypt_field
from app.core.db.ids import uuid7
from app.core.http.deps import TenantDB
from app.core.http.errors import NotFound
from app.modules.access.actor import CurrentActor, self_only
from app.modules.comms import notices, sender
from app.modules.comms.models import Notice, NoticeReceipt, PushDevice

router = APIRouter()


@router.get("/notices", dependencies=[self_only()])
async def my_notices(actor: CurrentActor, db: TenantDB) -> dict[str, object]:
    rows = (
        await db.execute(
            select(Notice, NoticeReceipt)
            .join(NoticeReceipt, NoticeReceipt.notice_id == Notice.id)
            .where(NoticeReceipt.account_id == actor.account_id, Notice.status == "published")
            .order_by(Notice.published_at.desc())
            .limit(100)
        )
    ).all()
    return {
        "items": [notices.notice_out(n, r) for n, r in rows],
        "unread": sum(1 for _, r in rows if r.read_at is None),
    }


async def _receipt(db: TenantDB, account_id: uuid.UUID, notice_id: uuid.UUID) -> NoticeReceipt:
    r = (
        await db.execute(
            select(NoticeReceipt).where(
                NoticeReceipt.notice_id == notice_id, NoticeReceipt.account_id == account_id
            )
        )
    ).scalar_one_or_none()
    if r is None:
        raise NotFound(code="record.not_found")
    return r


@router.post("/notices/{notice_id}/read", dependencies=[self_only()])
async def read(notice_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    r = await _receipt(db, actor.account_id, notice_id)
    r.read_at = r.read_at or datetime.now(UTC)
    return {"read_at": r.read_at.isoformat()}


@router.post("/notices/{notice_id}/acknowledge", dependencies=[self_only()])
async def acknowledge(notice_id: uuid.UUID, actor: CurrentActor, db: TenantDB) -> dict[str, Any]:
    r = await _receipt(db, actor.account_id, notice_id)
    now = datetime.now(UTC)
    r.read_at = r.read_at or now
    r.acked_at = r.acked_at or now
    return {"read_at": r.read_at.isoformat(), "acked_at": r.acked_at.isoformat()}


class PushIn(BaseModel):
    platform: Literal["android", "ios", "web"]
    token: str = Field(min_length=10, max_length=4096)


@router.put("/push-devices", dependencies=[self_only()])
async def register_push(body: PushIn, actor: CurrentActor, db: TenantDB) -> dict[str, str]:
    ins = insert(PushDevice).values(
        id=uuid7(),
        org_id=actor.org_id,
        account_id=actor.account_id,
        platform=body.platform,
        token=encrypt_field(body.token, sender.PURPOSE),
        token_hash=sender.token_hash(body.token),
        last_seen=datetime.now(UTC),
    )
    await db.execute(
        ins.on_conflict_do_update(
            index_elements=["org_id", "token_hash"],
            set_={
                "account_id": actor.account_id,
                "last_seen": datetime.now(UTC),
                "platform": body.platform,
            },
        )
    )
    return {"status": "saved"}
