import json
import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.events import outbox
from app.core.events.handlers import handlers_for
from app.core.events.models import OutboxEvent
from app.modules.comms.webhook_router import sign
from tests.access_helpers import switch_on
from tests.people_helpers import P

C = "/api/v1/comms"
APP_SECRET = "meta-app-secret-123"


async def run_events(org_id: uuid.UUID, *names: str) -> int:
    """What the worker would do: every handler for every pending event of these names."""
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    ran = 0
    try:
        async with sessions() as db:
            rows = (
                await db.execute(
                    select(OutboxEvent.id, OutboxEvent.name).where(
                        OutboxEvent.org_id == org_id, OutboxEvent.name.in_(names)
                    )
                )
            ).all()
        for eid, name in rows:
            for h in handlers_for(name):
                if await outbox.process_event(sessions, h.name, eid):
                    ran += 1
    finally:
        await engine.dispose()
    return ran


async def setting(
    client: AsyncClient, owner: dict[str, str], school: Any, key: str, value: Any
) -> None:
    r = await client.put(
        "/api/v1/platform/settings",
        headers=owner,
        json={"module": "comms", "key": key, "value": value, "school_id": str(school)},
    )
    assert r.status_code == 200, r.text


async def comms_on(
    client: AsyncClient, owner: dict[str, str], setup: Any, quiet: bool = False
) -> None:
    await switch_on(setup.org_id, setup.jaipur, "comms")
    for ch in ("whatsapp", "sms", "push", "email"):
        r = await client.put(
            f"{C}/providers",
            headers=owner,
            json={
                "school_id": str(setup.jaipur),
                "channel": ch,
                "provider": "fake",
                "secret": {"app_secret": APP_SECRET, "verify_token": "verify-me"},
            },
        )
        assert r.status_code == 200, r.text
    for lang, wa, sms in (
        ("hi", "absence_alert_hi", "1107161234567890123"),
        ("en", "absence_alert_en", "1107161234567890124"),
    ):
        body = (
            "प्रिय अभिभावक, {{student}} आज {{date}} को {{school}} में अनुपस्थित दर्ज हैं।"
            if lang == "hi"
            else "Dear parent, {{student}} is absent at {{school}} today, {{date}}."
        )
        for ch, extra in (
            ("whatsapp", {"whatsapp_name": wa}),
            ("sms", {"dlt_template_id": sms, "sender": "CLSHIV"}),
        ):
            r = await client.put(
                f"{C}/templates",
                headers=owner,
                json={
                    "school_id": str(setup.jaipur),
                    "key": "absence_alert",
                    "channel": ch,
                    "language": lang,
                    "body": body,
                    **extra,
                },
            )
            assert r.status_code == 200, r.text
    if not quiet:  # tests run at any hour; no quiet hours unless a test wants them
        await setting(client, owner, setup.jaipur, "quiet_start", "00:00")
        await setting(client, owner, setup.jaipur, "quiet_end", "00:00")


async def guardian(
    client: AsyncClient,
    owner: dict[str, str],
    kid: dict[str, Any],
    phone: str,
    language: str = "hi",
    whatsapp: bool = True,
    fees: bool = True,
) -> dict[str, Any]:
    r = await client.post(
        f"{P}/students/{kid['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "gets_fee_messages": fees,
            "guardian": {
                "first_name": "Sunita",
                "last_name": "Verma",
                "phones": [phone],
                "preferred_language": language,
            },
        },
    )
    assert r.status_code == 201, r.text
    g = r.json()["items"][0]
    if whatsapp:
        c = await client.post(
            f"{P}/students/{kid['id']}/consents",
            headers=owner,
            json={
                "purpose": "whatsapp",
                "given": True,
                "method": "paper",
                "guardian_id": g["id"],
                "paper_kept_at": "Office consent file",
            },
        )
        assert c.status_code == 201, c.text
    return g


def status_hook(provider_id: str, status: str) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(
        {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "statuses": [
                                    {
                                        "id": provider_id,
                                        "status": status,
                                        "timestamp": "1767000000",
                                        **(
                                            {
                                                "errors": [
                                                    {
                                                        "code": 131026,
                                                        "title": "Message undeliverable",
                                                    }
                                                ]
                                            }
                                            if status == "failed"
                                            else {}
                                        ),
                                    }
                                ]
                            },
                        }
                    ]
                }
            ],
        }
    ).encode()
    return body, {"X-Hub-Signature-256": sign(APP_SECRET, body), "Content-Type": "application/json"}
