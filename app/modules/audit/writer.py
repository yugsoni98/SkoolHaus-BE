"""Writing audit rows into each organisation's hash chain.

Each row's hash is SHA-256 over the previous row's hash and the row's canonical JSON. A
transaction-level advisory lock per organisation keeps the chain in strict order even when
requests run in parallel; the lock is released when the transaction ends.
"""

import hashlib
import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.db.session import unit_of_work
from app.core.db.tenant import maybe_tenant
from app.core.http.context import request_meta

GENESIS = "0" * 64
MASK = "***"
_SECRET_WORDS = ("password", "secret", "token", "hash", "otp", "recovery", "pin")


def mask(changes: Any, extra: frozenset[str] = frozenset()) -> Any:
    """Replace values whose key names a secret, or is listed as sensitive, with ***."""
    if isinstance(changes, Mapping):
        out = {}
        for k, v in changes.items():
            key = str(k)
            if key in extra or any(w in key.lower() for w in _SECRET_WORDS):
                out[key] = MASK
            else:
                out[key] = mask(v, extra)
        return out
    if isinstance(changes, list | tuple):
        return [mask(v, extra) for v in changes]
    return changes


def _plain(v: Any) -> Any:
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, datetime):
        return v.astimezone(UTC).isoformat()
    return v


def canonical(row: Mapping[str, Any]) -> bytes:
    fields = (
        "id",
        "org_id",
        "occurred_at",
        "actor_account_id",
        "actor_kind",
        "impersonated_by",
        "action",
        "target_type",
        "target_id",
        "changes",
        "ip",
        "user_agent",
        "request_id",
        "seq",
        "prev_hash",
    )
    data = {f: _plain(row.get(f)) for f in fields}
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    ).encode()


def row_hash(row: Mapping[str, Any]) -> str:
    prev = str(row["prev_hash"]).encode()
    return hashlib.sha256(prev + b"|" + canonical(row)).hexdigest()


async def _current_org(db: AsyncSession) -> str:
    return str(
        (await db.execute(text("SELECT current_setting('app.org_id', true)"))).scalar() or ""
    )


async def audit(
    db: AsyncSession,
    action: str,
    *,
    org_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    changes: Mapping[str, Any] | None = None,
    actor_account_id: uuid.UUID | None = None,
    actor_kind: str | None = None,
    impersonated_by: uuid.UUID | None = None,
    sensitive: frozenset[str] = frozenset(),
) -> uuid.UUID:
    """Append one audit row in the caller's transaction. Actor and request details come from
    the request context unless given."""
    meta = request_meta()
    ctx = maybe_tenant()
    org = org_id or (ctx.org_id if ctx else None)
    if org is None:
        raise RuntimeError("audit needs an organisation")
    account = actor_account_id or meta.account_id or (ctx.user_id if ctx else None)
    kind = actor_kind or meta.actor_kind or ("account" if account else "system")
    supported_by = impersonated_by or meta.impersonated_by

    previous = await _current_org(db)
    if previous != str(org):
        await db.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org)})
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"audit:{org}"}
    )
    last = (
        await db.execute(
            text("SELECT seq, hash FROM audit_event WHERE org_id = :o ORDER BY seq DESC LIMIT 1"),
            {"o": org},
        )
    ).first()
    row: dict[str, Any] = {
        "id": uuid7(),
        "org_id": org,
        "occurred_at": datetime.now(UTC),
        "actor_account_id": account,
        "actor_kind": kind,
        "impersonated_by": supported_by,
        "action": action,
        "target_type": target_type,
        "target_id": str(target_id) if target_id is not None else None,
        "changes": mask(dict(changes or {}), sensitive),
        "ip": meta.ip,
        "user_agent": meta.user_agent,
        "request_id": meta.request_id,
        "seq": (last.seq + 1) if last else 1,
        "prev_hash": last.hash if last else GENESIS,
    }
    # Round-trip the changes through JSON so the hash matches what the database returns.
    row["changes"] = json.loads(json.dumps(row["changes"], default=str))
    row["hash"] = row_hash(row)
    await db.execute(
        text("""
        INSERT INTO audit_event (id, org_id, occurred_at, actor_account_id, actor_kind,
            impersonated_by, action, target_type, target_id, changes, ip, user_agent,
            request_id, seq, prev_hash, hash)
        VALUES (:id, :org_id, :occurred_at, :actor_account_id, :actor_kind, :impersonated_by,
            :action, :target_type, :target_id, CAST(:changes AS jsonb), :ip, :user_agent,
            :request_id, :seq, :prev_hash, :hash)
    """),
        {**row, "changes": json.dumps(row["changes"])},
    )
    if previous != str(org):
        await db.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": previous})
    return row["id"]  # type: ignore[no-any-return]


async def audit_committed(action: str, *, org_id: uuid.UUID, **kw: Any) -> None:
    """Write an audit row in its own transaction, for events that must stay recorded even
    though the request that caused them fails (a wrong password, a reused refresh token)."""
    async with unit_of_work() as db:
        await audit(db, action, org_id=org_id, **kw)


def subject_hash(subject: str) -> str:
    from app.core.config import get_settings

    key = get_settings().secret_key.encode()
    return hashlib.sha256(key + b"|security_log|" + subject.encode()).hexdigest()


async def security_event(
    kind: str, subject: str | None = None, detail: Mapping[str, Any] | None = None
) -> None:
    """A platform-level security record, committed at once, for sign-in events that belong
    to no known organisation. Identifiers are stored only as keyed hashes."""
    meta = request_meta()
    async with unit_of_work() as db:
        await db.execute(
            text("""
            INSERT INTO security_log (id, kind, subject_hash, ip, user_agent, request_id, detail)
            VALUES (:id, :kind, :subject, :ip, :ua, :rid, CAST(:detail AS jsonb))
        """),
            {
                "id": uuid7(),
                "kind": kind,
                "subject": subject_hash(subject) if subject else None,
                "ip": meta.ip,
                "ua": meta.user_agent,
                "rid": meta.request_id,
                "detail": json.dumps(mask(dict(detail or {})), default=str),
            },
        )


async def redact_for(
    db: AsyncSession,
    obj: Any,
    can_read: Any,
    target_type: str,
    target_id: uuid.UUID | str,
    *,
    supported: bool = False,
) -> dict[str, Any]:
    """Serialise a response model for the caller: sensitive fields they can't read are dropped
    (all of them while a support operator is signed in), and each one they do read is
    written to the audit log."""
    from app.core.http.sensitive import redact

    reads: list[tuple[str, str]] = []
    data = redact(
        obj,
        (lambda _c: False) if supported else can_read,
        lambda field, meta: reads.append((field, meta.tag)),
    )
    for field, tag in reads:
        await audit(
            db,
            f"sensitive.read.{tag}",
            target_type=target_type,
            target_id=target_id,
            changes={"field": field},
        )
    return data
