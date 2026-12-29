import struct
import uuid
import zlib

from httpx import AsyncClient

from tests.fees_helpers import F, fee_school, kid, staff
from tests.identity_helpers import bearer, random_phone, token_for
from tests.people_helpers import P

S = "/api/v1/platform/schools"


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def _pixels(w: int, h: int, ch: int) -> list[bytes]:
    return [
        bytes((x * 40 + y * 10 + c * 30) % 256 for x in range(w) for c in range(ch))
        for y in range(h)
    ]


def _png(w: int = 4, h: int = 5, alpha: bool = True) -> bytes:
    """A tiny real PNG, each row with another filter type, so decoding is exercised."""
    ch = 4 if alpha else 3
    rows = _pixels(w, h, ch)
    raw = bytearray()
    prev = bytes(w * ch)
    for y, row in enumerate(rows):
        f = y % 5
        raw.append(f)
        for x in range(len(row)):
            a = row[x - ch] if x >= ch else 0
            b = prev[x]
            c = prev[x - ch] if x >= ch else 0
            pred = [0, a, b, (a + b) >> 1, _paeth(a, b, c)][f]
            raw.append((row[x] - pred) & 0xFF)
        prev = row

    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + crc

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6 if alpha else 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


def _jpeg(w: int = 16, h: int = 8) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    comps = b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, h, w, 3) + comps
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


async def test_school_logo_upload_and_who_sees_it(client: AsyncClient) -> None:
    setup, owner, year, secs, _heads, _st = await fee_school(client)
    url = f"{S}/{setup.jaipur}/logo"

    # Only PNG or JPEG, and only someone who manages the school
    bad = await client.put(url, headers=owner, content=b"GIF89a....")
    assert bad.status_code == 422
    teacher = await staff(setup, "subject_teacher")
    assert (await client.put(url, headers=teacher, content=_png())).status_code == 403

    r = await client.put(url, headers=owner, content=_png())
    assert r.status_code == 200, r.text
    key = r.json()["branding"]["logo_key"]
    assert key

    # A patch can't point the logo at another file
    p = await client.patch(
        f"{S}/{setup.jaipur}",
        headers=owner,
        json={"branding": {"logo_key": str(uuid.uuid4()), "primary": "#1E40AF"}},
    )
    assert p.status_code == 200, p.text
    assert p.json()["branding"]["logo_key"] == key
    assert p.json()["branding"]["primary"] == "#1E40AF"

    # A parent of a pupil there sees the school's name and logo
    a = await kid(client, owner, setup, secs["Class 1 A"]["id"], "Asha")
    g = await client.post(
        f"{P}/students/{a['id']}/guardians",
        headers=owner,
        json={
            "relation": "mother",
            "guardian": {"first_name": "Neha", "last_name": "Rao", "phones": [random_phone()]},
        },
    )
    inv = await client.post(f"{P}/guardians/{g.json()['items'][0]['id']}/invite", headers=owner)
    parent = bearer(await token_for(setup.org_id, uuid.UUID(inv.json()["account_id"])))
    mine = (await client.get("/api/v1/me/schools", headers=parent)).json()["items"]
    assert [x["id"] for x in mine] == [str(setup.jaipur)]
    assert mine[0]["logo_version"] == key
    img = await client.get(f"/api/v1/me/schools/{setup.jaipur}/logo", headers=parent)
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"
    assert img.content.startswith(b"\x89PNG")

    # Not another school of the organisation
    other = await client.get(f"/api/v1/me/schools/{setup.ajmer}/logo", headers=parent)
    assert other.status_code == 404

    # Receipts carry the logo and the Powered by line
    await client.post(
        f"{F}/invoices/generate", headers=owner, params={"year_id": year["id"], "dry_run": "false"}
    )
    desk = await staff(setup, "front_desk")
    pay = await client.post(
        f"{F}/payments", headers=desk, json={"student_id": a["id"], "amount": 500, "method": "cash"}
    )
    pdf = await client.get(f"{F}/payments/{pay.json()['id']}/receipt.pdf", headers=desk)
    assert pdf.status_code == 200
    assert b"/Im1 Do" in pdf.content
    assert b"/SMask" in pdf.content
    assert b"/Im2 Do" in pdf.content
    assert b"Powered by SkoolHaus" in pdf.content

    # A JPEG replaces it; removing it drops the logo from the PDF and the list
    r = await client.put(url, headers=owner, content=_jpeg())
    assert r.status_code == 200, r.text
    pdf = await client.get(f"{F}/payments/{pay.json()['id']}/receipt.pdf", headers=desk)
    assert b"/DCTDecode" in pdf.content
    r = await client.delete(url, headers=owner)
    assert r.json()["branding"].get("logo_key") is None
    pdf = await client.get(f"{F}/payments/{pay.json()['id']}/receipt.pdf", headers=desk)
    assert b"/Im1" not in pdf.content
    assert b"Powered by SkoolHaus" in pdf.content
    gone = await client.get(f"/api/v1/me/schools/{setup.jaipur}/logo", headers=parent)
    assert gone.status_code == 404


async def test_png_decoder_matches_the_pixels() -> None:
    from app.modules.platform.logo import decode

    rgb = decode(_png(alpha=False))
    assert (rgb.width, rgb.height, rgb.colors, rgb.alpha) == (4, 5, 3, None)
    assert zlib.decompress(rgb.data) == b"".join(_pixels(4, 5, 3))
    rgba = decode(_png(alpha=True))
    rows = _pixels(4, 5, 4)
    assert zlib.decompress(rgba.data) == b"".join(
        bytes(r[i + k] for i in range(0, len(r), 4) for k in range(3)) for r in rows
    )
    assert zlib.decompress(rgba.alpha or b"") == b"".join(r[3::4] for r in rows)
    j = decode(_jpeg(16, 8))
    assert (j.width, j.height, j.colors, j.filter) == (16, 8, 3, "DCTDecode")
