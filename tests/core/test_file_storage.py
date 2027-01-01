"""Files on local disk never block the event loop, and an S3-compatible bucket can take
their place, chosen by settings. boto3 is stubbed; nothing leaves the machine."""

import io
import threading
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from httpx import AsyncClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.files import storage
from app.core.http.errors import NotFound
from tests.access_helpers import make_org_setup

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class StubS3:
    """Just the two calls storage makes, with what a real bucket would check."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}
        self.threads: set[str] = set()

    def put_object(self, **kw: Any) -> dict[str, Any]:
        self.threads.add(threading.current_thread().name)
        self.objects[(kw["Bucket"], kw["Key"])] = kw
        return {"ETag": '"x"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.threads.add(threading.current_thread().name)
        obj = self.objects.get((Bucket, Key))
        if obj is None:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "gone"}}, "GetObject")
        return {"Body": io.BytesIO(obj["Body"])}


@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch) -> StubS3:
    made: list[StubS3] = []

    def factory(s: Settings) -> StubS3:
        made.append(StubS3(s))
        return made[-1]

    s = get_settings()
    monkeypatch.setattr(storage, "CLIENT_FACTORY", factory)
    monkeypatch.setattr(s, "files_backend", "s3")
    monkeypatch.setattr(s, "files_s3_bucket", "skoolhaus-files")
    monkeypatch.setattr(s, "files_s3_endpoint_url", "https://r2.example.invalid")
    monkeypatch.setattr(s, "files_s3_prefix", "prod/")
    monkeypatch.setattr(s, "files_s3_sse", "AES256")
    backend = storage.backend()
    assert isinstance(backend, storage.S3Backend)
    return made[0]


async def test_files_go_to_the_bucket_and_come_back(client: AsyncClient, s3: StubS3) -> None:
    setup = await make_org_setup()
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        row = await storage.save(db, setup.org_id, setup.jaipur, PNG, "photo.png", None)
        made = await storage.save_generated(
            db, setup.org_id, None, b"a,b\n", "list.csv", "text/csv", None
        )
    put = s3.objects[("skoolhaus-files", f"prod/{setup.org_id}/{row.id}")]
    assert put["Body"] == PNG
    assert put["ContentType"] == "image/png"
    assert put["ServerSideEncryption"] == "AES256"
    assert ("skoolhaus-files", f"prod/{setup.org_id}/{made.id}") in s3.objects
    assert s3.settings.files_s3_endpoint_url == "https://r2.example.invalid"
    # Every call to boto3 ran in a worker thread, never on the event loop.
    assert threading.main_thread().name not in s3.threads

    token = storage.link_token(setup.org_id, row.id, setup.owner_id)
    r = await client.get("/api/v1/files/download", params={"t": token})
    assert r.status_code == 200
    assert r.content == PNG

    s3.objects.clear()
    with pytest.raises(NotFound):
        await storage.read(row)


async def test_local_writes_run_in_a_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))
    seen: list[str] = []
    real = storage._write

    def spy(path: Path, data: bytes) -> None:
        seen.append(threading.current_thread().name)
        real(path, data)

    monkeypatch.setattr(storage, "_write", spy)
    setup = await make_org_setup()
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        row = await storage.save(db, setup.org_id, setup.jaipur, PNG, "photo.png", None)
    assert seen
    assert threading.main_thread().name not in seen
    assert (tmp_path / row.storage_key).read_bytes() == PNG
    assert await storage.read(row) == PNG


def test_a_bucket_is_required_for_s3() -> None:
    with pytest.raises(ValidationError, match="FILES_S3_BUCKET"):
        Settings(app_env="local", files_backend="s3")
