"""Private file storage. Development keeps files in a local folder; a deployment swaps in an
S3-compatible bucket behind the same three calls."""

import hashlib
import hmac
import time
import uuid
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db.ids import uuid7
from app.core.files.models import FileObject
from app.core.http.errors import NotFound, ValidationFailed

ALLOWED = ("application/pdf", "image/jpeg", "image/png", "image/webp")


def sniff(data: bytes) -> str | None:
    """The content type the bytes say, whatever the file is called."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _root() -> Path:
    return Path(get_settings().files_dir)


async def save(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    data: bytes,
    name: str | None,
    actor_id: uuid.UUID | None,
) -> FileObject:
    limit = get_settings().files_max_bytes
    if not data:
        raise ValidationFailed("The file is empty", code="file.empty")
    if len(data) > limit:
        raise ValidationFailed(
            f"Files can be up to {limit // (1024 * 1024)} MB", code="file.too_large"
        )
    kind = sniff(data)
    if kind not in ALLOWED:
        raise ValidationFailed("Upload a PDF, JPEG, PNG or WebP file", code="file.type")
    file_id = uuid7()
    key = f"{org_id}/{file_id}"
    path = _root() / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    row = FileObject(
        id=file_id,
        org_id=org_id,
        school_id=school_id,
        storage_key=key,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        content_type=kind,
        original_name=(name or "")[:200] or None,
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    return row


async def save_generated(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    data: bytes,
    name: str,
    content_type: str,
    actor_id: uuid.UUID | None,
) -> FileObject:
    """A file SkoolHaus made itself, such as an export. Never used for uploads."""
    file_id = uuid7()
    key = f"{org_id}/{file_id}"
    path = _root() / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    row = FileObject(
        id=file_id,
        org_id=org_id,
        school_id=school_id,
        storage_key=key,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        content_type=content_type,
        original_name=name[:200],
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    return row


def read(row: FileObject) -> bytes:
    path = _root() / row.storage_key
    if not path.is_file():
        raise NotFound(code="file.not_found")
    return path.read_bytes()


def _sig(payload: str) -> str:
    key = hashlib.sha256(f"files:{get_settings().secret_key}".encode()).digest()
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()[:32]


def link_token(
    org_id: uuid.UUID, file_id: uuid.UUID, account_id: uuid.UUID, now: float | None = None
) -> str:
    """A short-lived download ticket bound to the account that asked for it."""
    exp = int((now or time.time()) + get_settings().file_link_seconds)
    payload = f"{org_id}.{file_id}.{account_id}.{exp}"
    return f"{payload}.{_sig(payload)}"


def check_token(token: str, now: float | None = None) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    try:
        org, fid, acct, exp, sig = token.split(".")
        payload = f"{org}.{fid}.{acct}.{exp}"
        if not hmac.compare_digest(sig, _sig(payload)):
            raise ValueError
        if int(exp) < (now or time.time()):
            raise ValueError
        return uuid.UUID(org), uuid.UUID(fid), uuid.UUID(acct)
    except ValueError as exc:
        raise NotFound(code="file.link_invalid") from exc
