"""A tiny PDF writer for plain documents such as receipts: A4, Helvetica, lines of text.
Enough for printouts until a layout engine is chosen."""

from functools import lru_cache
from pathlib import Path
from typing import Any


def _esc(s: str) -> str:
    out = s.encode("latin-1", "replace").decode("latin-1")
    return out.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


FOOTER = "Powered by SkoolHaus"
_MARK = Path(__file__).resolve().parent.parent / "assets" / "powered-by.png"


@lru_cache(maxsize=1)
def _powered_by() -> Any:
    """The SkoolHaus "Powered by" pixel mark, decoded once per process."""
    from app.modules.platform.logo import decode

    try:
        return decode(_MARK.read_bytes())
    except Exception:  # without the file, the footer falls back to plain text
        return None


def _image_objects(logo: Any, first: int) -> list[bytes]:
    """The image (and its transparency mask) as PDF objects numbered from first."""
    objs: list[bytes] = []
    smask = b""
    if logo.alpha is not None:
        smask = f" /SMask {first + 1} 0 R".encode()
    cs = b"/DeviceRGB" if logo.colors == 3 else b"/DeviceGray"
    head = (
        f"<< /Type /XObject /Subtype /Image /Width {logo.width} /Height {logo.height} "
        f"/BitsPerComponent 8 /Filter /{logo.filter} /Length {len(logo.data)} /ColorSpace "
    ).encode()
    objs.append(head + cs + smask + b" >>\nstream\n" + logo.data + b"\nendstream")
    if logo.alpha is not None:
        objs.append(
            (
                f"<< /Type /XObject /Subtype /Image /Width {logo.width} /Height {logo.height} "
                f"/BitsPerComponent 8 /ColorSpace /DeviceGray /Filter /FlateDecode "
                f"/Length {len(logo.alpha)} >>\nstream\n"
            ).encode()
            + logo.alpha
            + b"\nendstream"
        )
    return objs


def text_pdf(
    lines: list[tuple[str, int, bool]],
    title: str = "Document",
    logo: Any = None,
    footer: str | None = FOOTER,
) -> bytes:
    """lines: (text, font size, bold). Rupee signs are written as Rs because the built-in
    fonts have no rupee glyph. logo is the school's own logo (platform.logo.Image), drawn at
    the top right; the footer carries the small "Powered by SkoolHaus" line."""
    y = 800
    ops = []
    if logo is not None:
        box = 64.0
        scale = min(box / logo.width, box / logo.height)
        w, h = logo.width * scale, logo.height * scale
        ops.append(f"q {w:.2f} 0 0 {h:.2f} {595 - 56 - w:.2f} {842 - 40 - h:.2f} cm /Im1 Do Q")
    ops.append("BT")
    for text, size, bold in lines:
        ops.append(f"/{'F2' if bold else 'F1'} {size} Tf 1 0 0 1 56 {y} Tm ({_esc(text)}) Tj")
        y -= int(size * 1.6)
        if y < 60:
            break
    ops.append("ET")
    mark = _powered_by() if footer == FOOTER else None
    if mark is not None:
        h = 11.0
        w = mark.width * h / mark.height
        ops.append(f"q {w:.2f} 0 0 {h:.2f} 56 24 cm /Im2 Do Q")
    elif footer:
        ops.append(f"BT 0.45 g /F1 8 Tf 1 0 0 1 56 28 Tm ({_esc(footer)}) Tj ET")
    stream = "\n".join(ops).encode("latin-1")
    images: list[bytes] = []
    names: list[str] = []
    for name, img in (("Im1", logo), ("Im2", mark)):
        if img is not None:
            names.append(f"/{name} {8 + len(images)} 0 R")
            images += _image_objects(img, 8 + len(images))
    xobj = f" /XObject << {' '.join(names)} >>".encode() if names else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /F2 6 0 R >>" + xobj + b" >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        b"<< /Title ("
        + _esc(title).encode("latin-1")
        + b") /Producer (SkoolHaus) /Creator ("
        + _esc(footer or "SkoolHaus").encode("latin-1")
        + b") >>",
        *images,
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 7 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def rupees(paise: int) -> str:
    """Indian grouping: 1,23,456.50"""
    sign = "-" if paise < 0 else ""
    r, p = divmod(abs(paise), 100)
    s = str(r)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"{sign}{s}.{p:02d}"
