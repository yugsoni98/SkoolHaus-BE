"""A school's own logo: upload, read back, and the pixels the PDF writer needs.

Only PNG and JPEG are taken, because both go into a PDF without an imaging library:
JPEG as it is, PNG by undoing its row filters here. The file id lives in
branding.logo_key, which only these calls change.
"""

import struct
import uuid
import zlib
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.files import storage
from app.core.files.models import FileObject
from app.core.http.errors import ValidationFailed
from app.modules.platform.models import School

MAX_BYTES = 1024 * 1024
MAX_SIDE = 2048
MARK = "school-logo"


@dataclass(frozen=True)
class Image:
    """What a PDF image object needs."""

    width: int
    height: int
    colors: int  # 1 grey, 3 RGB
    filter: str  # DCTDecode or FlateDecode
    data: bytes
    alpha: bytes | None = None  # FlateDecode grey mask, same size


def _jpeg(data: bytes) -> Image:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            raise ValueError("bad JPEG")
        marker = data[i + 1]
        length = struct.unpack(">H", data[i + 2 : i + 4])[0]
        # Start-of-frame markers carry the size and colour components
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            comps = data[i + 9]
            if comps not in (1, 3):
                raise ValueError("CMYK JPEG")
            return Image(w, h, comps, "DCTDecode", data)
        i += 2 + length
    raise ValueError("no JPEG frame")


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _png(data: bytes) -> Image:
    pos, idat = 8, bytearray()
    w = h = depth = ctype = interlace = 0
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        kind = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
        pos += 12 + length
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if depth != 8 or channels is None or interlace:
        raise ValueError("unsupported PNG")
    raw = zlib.decompress(bytes(idat))
    stride = w * channels
    out = bytearray()
    prev = bytearray(stride)
    p = 0
    for _ in range(h):
        f = raw[p]
        row = bytearray(raw[p + 1 : p + 1 + stride])
        p += 1 + stride
        for x in range(stride):
            a = row[x - channels] if x >= channels else 0
            b = prev[x]
            c = prev[x - channels] if x >= channels else 0
            if f == 1:
                row[x] = (row[x] + a) & 0xFF
            elif f == 2:
                row[x] = (row[x] + b) & 0xFF
            elif f == 3:
                row[x] = (row[x] + ((a + b) >> 1)) & 0xFF
            elif f == 4:
                row[x] = (row[x] + _paeth(a, b, c)) & 0xFF
        out += row
        prev = row
    colors = 1 if channels in (1, 2) else 3
    if channels in (1, 3):
        return Image(w, h, colors, "FlateDecode", zlib.compress(bytes(out)))
    pix, alpha = bytearray(), bytearray()
    for i in range(0, len(out), channels):
        pix += out[i : i + colors]
        alpha.append(out[i + colors])
    return Image(
        w, h, colors, "FlateDecode", zlib.compress(bytes(pix)), zlib.compress(bytes(alpha))
    )


def decode(data: bytes) -> Image:
    kind = storage.sniff(data)
    try:
        if kind == "image/jpeg":
            img = _jpeg(data)
        elif kind == "image/png":
            img = _png(data)
        else:
            raise ValueError("type")
    except (ValueError, struct.error, zlib.error, IndexError) as e:
        raise ValidationFailed(
            "Upload the logo as a PNG or JPEG image", code="platform.logo_type"
        ) from e
    if not (0 < img.width <= MAX_SIDE and 0 < img.height <= MAX_SIDE):
        raise ValidationFailed(
            f"The logo can be up to {MAX_SIDE} by {MAX_SIDE} pixels", code="platform.logo_size"
        )
    return img


async def save_logo(
    db: AsyncSession, school: School, data: bytes, actor_id: uuid.UUID | None
) -> FileObject:
    if len(data) > MAX_BYTES:
        raise ValidationFailed("The logo can be up to 1 MB", code="file.too_large")
    decode(data)
    row = await storage.save(db, school.org_id, school.id, data, MARK, actor_id)
    branding: dict[str, Any] = dict(school.branding or {})
    branding["logo_key"] = str(row.id)
    school.branding = branding
    school.updated_by = actor_id
    await db.flush()
    return row


async def logo_file(db: AsyncSession, school: School) -> FileObject | None:
    """The school's logo file, only if it was uploaded as this school's logo."""
    key = (school.branding or {}).get("logo_key")
    if not key:
        return None
    try:
        fid = uuid.UUID(str(key))
    except ValueError:
        return None
    row = await db.get(FileObject, fid)
    if row is None or row.school_id != school.id or row.original_name != MARK:
        return None
    if row.content_type not in ("image/png", "image/jpeg"):
        return None
    return row


async def logo_image(db: AsyncSession, school: School) -> Image | None:
    """The logo ready for a PDF, or None when there is none or it can't be read."""
    row = await logo_file(db, school)
    if row is None:
        return None
    try:
        return decode(await storage.read(row))
    except Exception:  # a missing or damaged file never stops a receipt
        return None
