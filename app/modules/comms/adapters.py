"""Senders for each channel. A school brings its own provider account; ClassHive never
sends through an account of its own.

- whatsapp/meta: WhatsApp Cloud API, a template message to /{phone-number-id}/messages
  with the template's body values by position.
- fake: for every channel, kept in memory for development and tests. Nothing leaves the
  process. FAKE.fail_next makes the next send on a channel fail, to test fallback.

SMS, email and app push have only the fake for now: which SMS gateway and push service a
school uses is its own choice, and each one's adapter is a small class like Meta's.
"""

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.modules.comms.templates import Resolved, positional

TRANSPORT: httpx.AsyncBaseTransport | None = None


class SendError(RuntimeError):
    pass


class Adapter(Protocol):
    name: str

    async def send(self, to: str, text: str, tpl: Resolved, values: dict[str, Any]) -> str: ...


@dataclass
class FakeBox:
    sent: list[dict[str, Any]] = field(default_factory=list)
    fail_next: set[str] = field(default_factory=set)


FAKE = FakeBox()


class Fake:
    name = "fake"

    def __init__(self, channel: str, config: dict[str, Any], secret: dict[str, Any]) -> None:
        self.channel = channel

    async def send(self, to: str, text: str, tpl: Resolved, values: dict[str, Any]) -> str:
        if self.channel in FAKE.fail_next:
            FAKE.fail_next.discard(self.channel)
            raise SendError(f"fake {self.channel}: refused")
        pid = f"fake.{self.channel}.{uuid.uuid4().hex[:16]}"
        FAKE.sent.append(
            {
                "id": pid,
                "channel": self.channel,
                "to": to,
                "text": text,
                "template": tpl.whatsapp_name or tpl.dlt_template_id,
                "language": tpl.language,
            }
        )
        return pid


class MetaWhatsApp:
    name = "meta"

    def __init__(self, channel: str, config: dict[str, Any], secret: dict[str, Any]) -> None:
        self.phone_id = str(config.get("phone_number_id", ""))
        self.version = str(config.get("api_version", "v21.0"))
        self.token = str(secret.get("access_token", ""))
        if not self.phone_id or not self.token:
            raise SendError("meta: phone number id and access token are needed")

    async def send(self, to: str, text: str, tpl: Resolved, values: dict[str, Any]) -> str:
        if not tpl.whatsapp_name:
            raise SendError("meta: the template has no approved name")
        body = {
            "messaging_product": "whatsapp",
            "to": to.lstrip("+"),
            "type": "template",
            "template": {
                "name": tpl.whatsapp_name,
                "language": {"code": tpl.whatsapp_language or tpl.language},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": v} for v in positional(tpl.body, values)
                        ],
                    }
                ],
            },
        }
        async with httpx.AsyncClient(
            base_url="https://graph.facebook.com", timeout=15, transport=TRANSPORT
        ) as c:
            try:
                r = await c.post(
                    f"/{self.version}/{self.phone_id}/messages",
                    json=body,
                    headers={"Authorization": f"Bearer {self.token}"},
                )
            except httpx.HTTPError as e:
                raise SendError(f"meta unreachable: {type(e).__name__}") from e
        if r.status_code >= 400:
            try:
                msg = r.json().get("error", {}).get("message", "")
            except ValueError:
                msg = ""
            raise SendError(f"meta {r.status_code}: {msg[:100]}")
        return str(r.json()["messages"][0]["id"])


ADAPTERS: dict[tuple[str, str], type[Fake] | type[MetaWhatsApp]] = {
    ("push", "fake"): Fake,
    ("whatsapp", "fake"): Fake,
    ("sms", "fake"): Fake,
    ("email", "fake"): Fake,
    ("whatsapp", "meta"): MetaWhatsApp,
}


def adapter(channel: str, provider: str, config: dict[str, Any], secret: dict[str, Any]) -> Adapter:
    cls = ADAPTERS.get((channel, provider))
    if cls is None:
        raise SendError(f"no adapter for {channel}/{provider}")
    return cls(channel, config, secret)
