import asyncio
import uuid

import pytest
from httpx import AsyncClient

from app.core.crypto import (
    clean_aadhaar,
    decrypt_field,
    encrypt_field,
    mask_aadhaar,
    reencrypt_field,
)
from app.core.db.session import unit_of_work
from app.core.db.tenant import apply_tenant
from app.core.files import storage
from app.core.files.sequences import format_number, next_number
from app.core.http.errors import NotFound, ValidationFailed
from tests.access_helpers import make_org_setup

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def test_aadhaar_checks_and_masks() -> None:
    assert clean_aadhaar("2345 6789 0124") == "234567890124"
    for bad in ("1234 5678 9012", "2345 6789 0123", "12345", "abcd efgh ijkl"):
        with pytest.raises(ValueError, match="Aadhaar"):
            clean_aadhaar(bad)
    token = encrypt_field("234567890124")
    assert "2345" not in token
    assert decrypt_field(token) == "234567890124"
    with pytest.raises(ValueError, match="decrypt"):
        decrypt_field(token, purpose="other")
    assert mask_aadhaar("0124") == "XXXX XXXX 0124"


def test_data_written_with_an_old_key_reads_after_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import config
    from app.modules.identity import totp

    base = config.get_settings()

    def use(identity: str, totp_keys: str) -> None:
        s = base.model_copy(
            update={"identity_encryption_key": identity, "totp_encryption_key": totp_keys}
        )
        monkeypatch.setattr("app.core.crypto.get_settings", lambda: s)
        monkeypatch.setattr("app.modules.identity.totp.get_settings", lambda: s)

    old, new = "o" * 44, "n" * 44
    use(old, old + "-totp")
    token = encrypt_field("234567890124")
    secret = totp.encrypt_secret("JBSWY3DPEHPK3PXP")
    use(f"{new},{old}", f"{new}-totp,{old}-totp")  # the new key in front, the old one kept
    assert decrypt_field(token) == "234567890124"
    assert totp.decrypt_secret(secret) == "JBSWY3DPEHPK3PXP"
    moved, moved_secret = reencrypt_field(token), totp.reencrypt_secret(secret)
    use(new, f"{new}-totp")  # once everything is moved, the old key can go
    assert decrypt_field(moved) == "234567890124"
    assert totp.decrypt_secret(moved_secret) == "JBSWY3DPEHPK3PXP"
    with pytest.raises(ValueError, match="decrypt"):
        decrypt_field(token)
    # Never SECRET_KEY once keys are set: a new SECRET_KEY leaves the data readable.
    use(new, f"{new}-totp")
    monkeypatch.setattr(
        "app.core.crypto.get_settings",
        lambda: base.model_copy(
            update={"identity_encryption_key": new, "secret_key": "another" * 8}
        ),
    )
    assert decrypt_field(moved) == "234567890124"


def test_sniff_by_bytes_not_name() -> None:
    assert storage.sniff(b"%PDF-1.7 ...") == "application/pdf"
    assert storage.sniff(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert storage.sniff(PNG) == "image/png"
    assert storage.sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert storage.sniff(b"<html><script>") is None


def test_link_tokens_expire_and_bind() -> None:
    org, fid, acct = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    t = storage.link_token(org, fid, acct, now=1000)
    assert storage.check_token(t, now=1100) == (org, fid, acct)
    with pytest.raises(NotFound):
        storage.check_token(t, now=1000 + 301)
    forged = t.replace(str(acct), str(uuid.uuid4()))
    with pytest.raises(NotFound):
        storage.check_token(forged, now=1100)


@pytest.mark.usefixtures("app")
async def test_save_download_and_numbers(client: AsyncClient, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "files_dir", str(tmp_path))
    setup = await make_org_setup()
    async with unit_of_work() as db:
        await apply_tenant(db, setup.org_id)
        with pytest.raises(ValidationFailed):
            await storage.save(db, setup.org_id, setup.jaipur, b"<html>", "x.pdf", None)
        with pytest.raises(ValidationFailed):
            await storage.save(
                db, setup.org_id, setup.jaipur, b"%PDF-" + b"0" * 6_000_000, "big.pdf", None
            )
        row = await storage.save(db, setup.org_id, setup.jaipur, PNG, "photo.png", None)
    token = storage.link_token(setup.org_id, row.id, setup.owner_id)
    r = await client.get("/api/v1/files/download", params={"t": token})
    assert r.status_code == 200
    assert r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "private, no-store"
    assert (
        await client.get("/api/v1/files/download", params={"t": token + "0"})
    ).status_code == 404

    async def take() -> int:
        async with unit_of_work() as db:
            await apply_tenant(db, setup.org_id)
            return await next_number(db, setup.org_id, setup.jaipur, "admission", 2027)

    got = await asyncio.gather(*(take() for _ in range(8)))
    assert sorted(got) == list(range(1, 9))
    assert (
        format_number("{short}/{year}/{seq:04d}", short="JPR", year=2027, seq=42) == "JPR/2027/0042"
    )
