"""Payment gateway adapters. Each school brings its own merchant account; the money goes
straight to the school, never through SkoolHaus.

razorpay: Orders API, refunds and payment listing over HTTPS with the school's key pair.
Webhooks are signed with HMAC-SHA256 of the raw body using the webhook secret, sent in
X-Razorpay-Signature, with a unique X-Razorpay-Event-Id for each event.

fake: the same contract kept in memory, for development and tests. It never makes a call
outside the process and cannot move money.
"""

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

TRANSPORT: httpx.AsyncBaseTransport | None = None
"""Tests swap in an httpx.MockTransport here; production leaves it None."""


class GatewayError(RuntimeError):
    pass


@dataclass(frozen=True)
class Credentials:
    key_id: str
    key_secret: str
    webhook_secret: str


class Gateway(Protocol):
    name: str

    async def create_order(self, amount: int, receipt: str, notes: dict[str, str]) -> str: ...

    async def refund(self, payment_id: str, amount: int, notes: dict[str, str]) -> str: ...

    async def payments_between(self, start: int, end: int) -> list[dict[str, Any]]: ...


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def signature_ok(secret: str, body: bytes, signature: str | None) -> bool:
    return bool(signature) and hmac.compare_digest(sign(secret, body), signature or "")


class Razorpay:
    name = "razorpay"
    base = "https://api.razorpay.com/v1"

    def __init__(self, creds: Credentials) -> None:
        self.creds = creds

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base,
            auth=(self.creds.key_id, self.creds.key_secret),
            timeout=15,
            transport=TRANSPORT,
        )

    async def _call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        async with self._client() as c:
            try:
                r = await c.request(method, path, **kw)
            except httpx.HTTPError as e:
                raise GatewayError(f"razorpay unreachable: {type(e).__name__}") from e
        if r.status_code >= 400:
            try:
                desc = r.json().get("error", {}).get("description", "")
            except ValueError:
                desc = ""
            raise GatewayError(f"razorpay {r.status_code}: {desc[:120]}")
        out: dict[str, Any] = r.json()
        return out

    async def create_order(self, amount: int, receipt: str, notes: dict[str, str]) -> str:
        body = {"amount": amount, "currency": "INR", "receipt": receipt[:40], "notes": notes}
        return str((await self._call("POST", "/orders", json=body))["id"])

    async def refund(self, payment_id: str, amount: int, notes: dict[str, str]) -> str:
        body = {"amount": amount, "speed": "normal", "notes": notes}
        return str((await self._call("POST", f"/payments/{payment_id}/refund", json=body))["id"])

    async def payments_between(self, start: int, end: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        skip = 0
        while True:
            page = await self._call(
                "GET", "/payments", params={"from": start, "to": end, "count": 100, "skip": skip}
            )
            items = page.get("items", [])
            out += items
            if len(items) < 100:
                return out
            skip += 100


@dataclass
class FakeLedger:
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    payments: dict[str, dict[str, Any]] = field(default_factory=dict)
    refunds: dict[str, dict[str, Any]] = field(default_factory=dict)


FAKE = FakeLedger()


class Fake:
    """Behaves like Razorpay's contract. capture() plays the customer paying."""

    name = "fake"

    def __init__(self, creds: Credentials) -> None:
        self.creds = creds

    async def create_order(self, amount: int, receipt: str, notes: dict[str, str]) -> str:
        oid = f"order_fake{uuid.uuid4().hex[:14]}"
        FAKE.orders[oid] = {"id": oid, "amount": amount, "receipt": receipt, "notes": notes}
        return oid

    async def refund(self, payment_id: str, amount: int, notes: dict[str, str]) -> str:
        pay = FAKE.payments.get(payment_id)
        if pay is None:
            raise GatewayError("fake: no such payment")
        if amount > pay["amount"] - pay["amount_refunded"]:
            raise GatewayError("fake: refund is more than the payment")
        pay["amount_refunded"] += amount
        rid = f"rfnd_fake{uuid.uuid4().hex[:14]}"
        FAKE.refunds[rid] = {"id": rid, "payment_id": payment_id, "amount": amount}
        return rid

    async def payments_between(self, start: int, end: int) -> list[dict[str, Any]]:
        return [p for p in FAKE.payments.values() if start <= p["created_at"] < end]

    def capture(
        self, order_id: str, created_at: int, amount: int | None = None
    ) -> tuple[bytes, dict[str, str]]:
        """The customer pays: returns the webhook body and headers the gateway would send."""
        order = FAKE.orders[order_id]
        pid = f"pay_fake{uuid.uuid4().hex[:14]}"
        pay = {
            "id": pid,
            "order_id": order_id,
            "amount": amount or order["amount"],
            "currency": "INR",
            "status": "captured",
            "method": "upi",
            "amount_refunded": 0,
            "created_at": created_at,
            "notes": order["notes"],
        }
        FAKE.payments[pid] = pay
        return self.event("payment.captured", {"payment": {"entity": pay}}, created_at)

    def event(
        self, name: str, payload: dict[str, Any], created_at: int
    ) -> tuple[bytes, dict[str, str]]:
        body = json.dumps(
            {"entity": "event", "event": name, "payload": payload, "created_at": created_at}
        ).encode()
        return body, {
            "X-Razorpay-Signature": sign(self.creds.webhook_secret, body),
            "X-Razorpay-Event-Id": f"evt_{uuid.uuid4().hex[:16]}",
            "Content-Type": "application/json",
        }


ADAPTERS: dict[str, type[Razorpay] | type[Fake]] = {"razorpay": Razorpay, "fake": Fake}


def adapter(provider: str, creds: Credentials) -> Gateway:
    try:
        return ADAPTERS[provider](creds)
    except KeyError:
        raise GatewayError(f"unknown provider {provider!r}") from None
