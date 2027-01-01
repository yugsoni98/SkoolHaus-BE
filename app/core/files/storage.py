"""Private file storage behind three calls (save, save_generated, read).

FILES_BACKEND picks where the bytes go:
- local: a folder (FILES_DIR), for development and a single server. Reads and writes run
  in a worker thread, so a large file never holds up other requests.
- s3: any S3-compatible bucket (AWS S3, Cloudflare R2, MinIO, DigitalOcean Spaces),
  set by FILES_S3_BUCKET, _ENDPOINT_URL, _REGION, _ACCESS_KEY_ID, _SECRET_ACCESS_KEY,
  _PREFIX and _SSE. Needed to run more than one API server. Turn on versioning on the
  bucket so a deleted or overwritten file can be got back.
"""

import asyncio
import hashlib
import hmac
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db.ids import uuid7
from app.core.files.models import FileObject
from app.core.http.errors import NotFound, ValidationFailed

ALLOWED = ("application/pdf", "image/jpeg", "image/png", "image/webp")
# Files background jobs make and read are kept under their own folder of the organisation,
# so the nightly clean-up can find bytes whose row is gone.
JOB_OUTPUT = "jobs/out"
JOB_INPUT = "jobs/in"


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


class Backend(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...

    async def listing(self, prefix: str) -> list[tuple[str, float]]: ...


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _read(path: Path) -> bytes:
    if not path.is_file():
        raise NotFound(code="file.not_found")
    return path.read_bytes()


def _walk(root: Path, prefix: str) -> list[tuple[str, float]]:
    base = root / prefix
    if not base.is_dir():
        return []
    return [
        (p.relative_to(root).as_posix(), p.stat().st_mtime) for p in base.rglob("*") if p.is_file()
    ]


class LocalBackend:
    def __init__(self, root: Path) -> None:
        self.root = root

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(_write, self.root / key, data)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(_read, self.root / key)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread((self.root / key).unlink, missing_ok=True)

    async def listing(self, prefix: str) -> list[tuple[str, float]]:
        return await asyncio.to_thread(_walk, self.root, prefix)


def _boto3_client(s: Settings) -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=s.files_s3_endpoint_url or None,
        region_name=s.files_s3_region or None,
        aws_access_key_id=s.files_s3_access_key_id or None,
        aws_secret_access_key=s.files_s3_secret_access_key or None,
        config=Config(retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=5),
    )


# Tests put a stub client here; moto is not used.
CLIENT_FACTORY: Callable[[Settings], Any] = _boto3_client


class S3Backend:
    def __init__(self, s: Settings) -> None:
        self.bucket = s.files_s3_bucket
        self.prefix = s.files_s3_prefix.strip("/")
        self.sse = s.files_s3_sse
        self.client = CLIENT_FACTORY(s)

    def _key(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        extra: dict[str, Any] = {"ServerSideEncryption": self.sse} if self.sse else {}
        await asyncio.to_thread(
            self.client.put_object,
            Bucket=self.bucket,
            Key=self._key(key),
            Body=data,
            ContentType=content_type,
            **extra,
        )

    async def get(self, key: str) -> bytes:
        from botocore.exceptions import ClientError

        def fetch() -> bytes:
            obj = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
            return bytes(obj["Body"].read())

        try:
            return await asyncio.to_thread(fetch)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
                raise NotFound(code="file.not_found") from exc
            raise

    async def delete(self, key: str) -> None:
        # S3 answers a delete of a missing key with success, so a retry is harmless.
        await asyncio.to_thread(self.client.delete_object, Bucket=self.bucket, Key=self._key(key))

    async def listing(self, prefix: str) -> list[tuple[str, float]]:
        cut = len(self._key(""))

        def walk() -> list[tuple[str, float]]:
            found: list[tuple[str, float]] = []
            pages = self.client.get_paginator("list_objects_v2")
            for page in pages.paginate(Bucket=self.bucket, Prefix=self._key(prefix)):
                for obj in page.get("Contents", []):
                    moment: datetime = obj["LastModified"]
                    found.append((str(obj["Key"])[cut:], moment.timestamp()))
            return found

        return await asyncio.to_thread(walk)


_s3: tuple[tuple[Any, ...], S3Backend] | None = None


def backend() -> Backend:
    global _s3
    s = get_settings()
    if s.files_backend == "s3":
        # One client while the settings stay the same: boto3 clients are thread-safe.
        key = (
            s.files_s3_bucket,
            s.files_s3_endpoint_url,
            s.files_s3_region,
            s.files_s3_access_key_id,
            s.files_s3_prefix,
            s.files_s3_sse,
            CLIENT_FACTORY,
        )
        if _s3 is None or _s3[0] != key:
            _s3 = (key, S3Backend(s))
        return _s3[1]
    return LocalBackend(_root())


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
    await backend().put(key, data, kind)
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
    folder: str = "",
) -> FileObject:
    """A file SkoolHaus made itself, such as an export. Never used for uploads. A background
    job's files go in a folder of their own (JOB_OUTPUT, JOB_INPUT)."""
    file_id = uuid7()
    key = f"{org_id}/{folder}/{file_id}" if folder else f"{org_id}/{file_id}"
    await backend().put(key, data, content_type)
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


async def save_job_input(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID | None,
    data: bytes,
    name: str,
    actor_id: uuid.UUID | None,
) -> FileObject:
    """An upload a background job reads, such as a student import sheet. It is never
    offered for download, and the job removes it when it ends."""
    limit = get_settings().files_max_bytes
    if not data:
        raise ValidationFailed("The file is empty", code="file.empty")
    if len(data) > limit:
        raise ValidationFailed(
            f"Files can be up to {limit // (1024 * 1024)} MB", code="file.too_large"
        )
    return await save_generated(
        db, org_id, school_id, data, name, "application/octet-stream", actor_id, JOB_INPUT
    )


async def read(row: FileObject) -> bytes:
    return await backend().get(row.storage_key)


async def delete_keys(keys: list[str]) -> None:
    """Remove stored files for good. Call it only after the rows that pointed to them are gone
    and committed (deletion requests send the keys through the outbox for this)."""
    b = backend()
    for key in keys:
        await b.delete(key)


async def list_keys(prefix: str) -> list[tuple[str, float]]:
    """Stored keys under a prefix, each with when it was written (seconds since 1970)."""
    return await backend().listing(prefix)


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
