"""Idempotency-Key: the same request sent twice makes one record.

A client that may send a request again (a double press, a retry after a dropped
connection) puts the same Idempotency-Key header on each copy. The first copy does the
work; the others wait for it on a database lock and then get the record it made, with 200
instead of 201. A key sent again with a different body is refused with 409, since the
client has mixed two requests up. Keys are kept for a day, per person.
"""

import hashlib
import json
import re
import uuid
from typing import Any

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import Conflict, ValidationFailed
from app.core.redis import get_redis

HEADER = "idempotency-key"
KEEP_S = 24 * 3600
_VALID = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")


def fingerprint(body: Any) -> str:
    raw = json.dumps(body, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()


class Idempotency:
    def __init__(self, key: str, fp: str) -> None:
        self.key = key
        self.fp = fp

    @staticmethod
    async def begin(
        db: AsyncSession, request: Request, who: uuid.UUID, scope: str, body: Any
    ) -> "Idempotency | None":
        raw = request.headers.get(HEADER)
        if raw is None:
            return None
        if not _VALID.match(raw):
            raise ValidationFailed(
                "Idempotency-Key must be 8 to 100 letters, digits or . _ : -",
                code="request.idempotency_key",
            )
        key = f"idem:{who}:{scope}:{raw}"
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})
        return Idempotency(key, fingerprint(body))

    async def earlier(self) -> uuid.UUID | None:
        """The record the first copy made, if there was one."""
        stored = await get_redis().get(self.key)
        if not stored:
            return None
        data = json.loads(stored if isinstance(stored, str) else stored.decode())
        if data["fp"] != self.fp:
            raise Conflict(
                "This Idempotency-Key was used for a different request",
                code="request.idempotency_mismatch",
            )
        return uuid.UUID(data["id"])

    async def remember(self, record_id: uuid.UUID) -> None:
        await get_redis().set(
            self.key, json.dumps({"id": str(record_id), "fp": self.fp}), ex=KEEP_S
        )
