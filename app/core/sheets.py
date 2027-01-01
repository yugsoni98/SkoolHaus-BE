"""Spreadsheets in and out: an upload may be Excel (.xlsx) or CSV, and a download is either.

Reading guards against hostile files: a size cap on the upload, a cap on the unpacked size of
an .xlsx (a zip), and row and column caps. Writing never lets a cell become a formula, so a
name like "=HYPERLINK(...)" typed into a form can't run in the office's spreadsheet app.
"""

import csv
import io
import zipfile
from datetime import date, datetime
from typing import Any

from fastapi import Response

from app.core.csvout import to_csv
from app.core.http.errors import ValidationFailed

MAX_UPLOAD = 5 * 1024 * 1024
MAX_UNPACKED = 60 * 1024 * 1024
MAX_ROWS = 10_000
MAX_COLS = 80
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def is_xlsx(raw: bytes) -> bool:
    return raw[:4] == b"PK\x03\x04"


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def read_rows(raw: bytes) -> list[list[str]]:
    """The first sheet of an .xlsx, or a CSV, as rows of text. Blank rows are dropped."""
    if len(raw) > MAX_UPLOAD:
        raise ValidationFailed("The file is over 5 MB", code="sheets.too_large")
    rows: list[list[str]] = []
    if is_xlsx(raw):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                    raise ValidationFailed("The file is too large inside", code="sheets.too_large")
            from openpyxl import load_workbook  # type: ignore[import-untyped]

            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except ValidationFailed:
            raise
        except Exception as e:  # a broken or password-locked file
            raise ValidationFailed(
                "Couldn't open that Excel file. Save it again as .xlsx or CSV.",
                code="sheets.unreadable",
            ) from e
        try:
            ws = wb.worksheets[0]
            for r in ws.iter_rows(values_only=True, max_col=MAX_COLS):
                row = [_cell(v) for v in r]
                if any(row):
                    rows.append(row)
                if len(rows) > MAX_ROWS + 1:
                    raise ValidationFailed("The file has over 10,000 rows", code="sheets.too_many")
        finally:
            wb.close()
    else:
        text = raw.decode("utf-8-sig", errors="replace")
        for r in csv.reader(io.StringIO(text)):
            row = [c.strip() for c in r[:MAX_COLS]]
            if any(row):
                rows.append(row)
            if len(rows) > MAX_ROWS + 1:
                raise ValidationFailed("The file has over 10,000 rows", code="sheets.too_many")
    return rows


def to_csv_text(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue()


def csv_bytes(header: list[str], rows: list[list[Any]]) -> bytes:
    """With a byte-order mark, so Excel reads Hindi and other names right."""
    return to_csv(header, [["" if v is None else v for v in r] for r in rows]).encode("utf-8-sig")


def xlsx_bytes(header: list[str], rows: list[list[Any]], title: str = "Sheet1") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font  # type: ignore[import-untyped]

    wb = Workbook(write_only=False)
    ws = wb.active
    assert ws is not None
    ws.title = title[:31] or "Sheet1"
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([None if v is None else v for v in r])
    for row in ws.iter_rows(min_row=2):
        for c in row:
            if isinstance(c.value, str):
                c.data_type = "s"  # text stays text, never a formula
    for i, h in enumerate(header, start=1):
        width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows[:200] if i <= len(r)])
        ws.column_dimensions[ws.cell(1, i).column_letter].width = min(max(width + 2, 8), 40)
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def download(
    header: list[str], rows: list[list[Any]], name: str, fmt: str, title: str = ""
) -> Response:
    """A file response; name has no extension, fmt is xlsx or csv."""
    body, filename, media = file_bytes(header, rows, name, fmt, title)
    return Response(
        body,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def file_bytes(
    header: list[str], rows: list[list[Any]], name: str, fmt: str, title: str = ""
) -> tuple[bytes, str, str]:
    """The file itself, its name with the extension, and its content type: what download()
    sends, for a background job to store instead."""
    if fmt == "xlsx":
        return xlsx_bytes(header, rows, title or name), f"{name}.xlsx", XLSX
    return csv_bytes(header, rows), f"{name}.csv", "text/csv; charset=utf-8"
