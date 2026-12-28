"""CSV files people open in Excel. A cell that starts like a formula is written with a
leading apostrophe so a spreadsheet shows it as text instead of running it; plain numbers,
phone numbers and amounts such as -250 or +91 98290 12345 are left alone."""

import csv
import io
import re
from collections.abc import Iterable
from typing import Any

_NUMBER = re.compile(r"^[+-]?[\d\s.,()]+$")


def safe_cell(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return value
    if value[0] in "=@\t\r" or (value[0] in "+-" and not _NUMBER.match(value)):
        return "'" + value
    return value


def to_csv(header: list[str], rows: Iterable[Iterable[Any]]) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(header)
    for r in rows:
        w.writerow([safe_cell(v) for v in r])
    return out.getvalue()
