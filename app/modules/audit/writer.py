"""Writing audit rows into each organisation's hash chain.

Each row's hash is SHA-256 over the previous row's hash and the row's canonical JSON. A
transaction-level advisory lock per organisation keeps the chain in strict order even when
requests run in parallel; the lock is released when the transaction ends.
"""

import hashlib
import hmac
import json
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.ids import uuid7
from app.core.db.session import unit_of_work
from app.core.db.tenant import maybe_tenant
from app.core.http.context import mark_audited, request_meta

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


# Fields whose values never go into the audit log, only that they changed and a keyed
# fingerprint: identity numbers, contact details, health, social category, income and bank
# details. Fields a response schema marks Sensitive are added by sensitive_names().
SENSITIVE_FIELDS = frozenset(
    {
        "aadhaar",
        "aadhaar_number",
        "aadhaar_last4",
        "name_as_aadhaar",
        "pen",
        "apaar_id",
        "udise_pen",
        "phone",
        "phones",
        "mobile",
        "alt_phone",
        "whatsapp",
        "email",
        "address",
        "blood_group",
        "cwsn",
        "impairment_code",
        "disability_percent",
        "disability_certificate",
        "allergies",
        "medical_notes",
        "health",
        "social_category",
        "minority",
        "bpl",
        "aay",
        "ews",
        "income_band",
        "income",
        "bank_account",
        "account_number",
        "ifsc",
        "bank_details",
        "upi_id",
    }
)


def sensitive_names(*models: Any) -> frozenset[str]:
    """SENSITIVE_FIELDS plus every field the given response schemas mark Sensitive."""
    from app.core.http.sensitive import sensitive_fields

    names = set(SENSITIVE_FIELDS)
    for m in models:
        names |= set(sensitive_fields(m))
    return frozenset(names)


def fingerprint(value: Any) -> str | None:
    """A keyed hash of a value (HMAC-SHA256 with AUDIT_HASH_KEY), so someone holding the
    value can later check whether it was the one recorded, but the log alone reveals nothing."""
    if value is None:
        return None
    from app.core.config import get_settings

    raw = json.dumps(_jsonable(value), sort_keys=True, default=str).encode()
    return hmac.new(get_settings().audit_key(), raw, hashlib.sha256).hexdigest()


def _jsonable(v: Any) -> Any:
    if isinstance(v, Mapping):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple | set | frozenset):
        return [_jsonable(x) for x in v]
    if isinstance(v, uuid.UUID | Decimal):
        return str(v)
    if isinstance(v, datetime):
        return v.astimezone(UTC).isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return v


def diff(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    sensitive: Iterable[str] = SENSITIVE_FIELDS,
) -> dict[str, Any]:
    """What changed, field by field: {"from": old, "to": new} for ordinary fields; for
    sensitive ones only that it changed and keyed fingerprints of the old and new values."""
    hidden = set(sensitive)
    out: dict[str, Any] = {}
    for key in sorted(set(before) | set(after)):
        old, new = _jsonable(before.get(key)), _jsonable(after.get(key))
        if old == new:
            continue
        if key in hidden:
            out[key] = {
                "changed": True,
                "from_fingerprint": fingerprint(old),
                "to_fingerprint": fingerprint(new),
            }
        else:
            out[key] = {"from": old, "to": new}
    return out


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
    # Rows from before school_id was recorded have none; their hashes must not change.
    if row.get("school_id") is not None:
        data["school_id"] = _plain(row["school_id"])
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
    school_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Append one audit row in the caller's transaction. Actor, school and request details
    come from the request context unless given."""
    meta = request_meta()
    ctx = maybe_tenant()
    org = org_id or (ctx.org_id if ctx else None)
    if org is None:
        raise RuntimeError("audit needs an organisation")
    account = actor_account_id or meta.account_id or (ctx.user_id if ctx else None)
    kind = actor_kind or meta.actor_kind or ("account" if account else "system")
    supported_by = impersonated_by or meta.impersonated_by
    school = school_id or (ctx.current_school_id if ctx else None)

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
        "target_id": str(target_id)[:64] if target_id is not None else None,
        "school_id": school,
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
            impersonated_by, action, target_type, target_id, school_id, changes, ip, user_agent,
            request_id, seq, prev_hash, hash)
        VALUES (:id, :org_id, :occurred_at, :actor_account_id, :actor_kind, :impersonated_by,
            :action, :target_type, :target_id, :school_id, CAST(:changes AS jsonb), :ip,
            :user_agent, :request_id, :seq, :prev_hash, :hash)
    """),
        {**row, "changes": json.dumps(row["changes"])},
    )
    if previous != str(org):
        await db.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": previous})
    mark_audited()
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


async def audit_download(
    db: AsyncSession,
    kind: str,
    *,
    fmt: str,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    rows: int | None = None,
    school_id: uuid.UUID | None = None,
    details: Mapping[str, Any] | None = None,
    **ids: Any,
) -> None:
    """Record a file someone took away: what it was (kind), its format, the records it was
    for and how many rows it held. The action is download.<kind>."""
    changes: dict[str, Any] = {"kind": kind, "format": fmt}
    if rows is not None:
        changes["rows"] = rows
    changes.update({k: None if v is None else str(v) for k, v in ids.items()})
    if details:
        changes["details"] = _jsonable(dict(details))
    await audit(
        db,
        f"download.{kind}",
        target_type=target_type,
        target_id=target_id,
        changes=changes,
        school_id=school_id,
    )
