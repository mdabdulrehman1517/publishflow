"""Monthly import CSV: a strict reader and a safe writer.

Contract (exact header, optional UTF-8 BOM):
    external_id,format,asset_names,caption,hashtags,local_date,local_time,timezone,utc_offset

* Parsed with Python's ``csv`` module (RFC 4180 quoting): quoted commas, quoted line breaks, doubled
  quotes and any Unicode survive unchanged. Nothing is ever evaluated: a caption that looks like a
  spreadsheet formula is plain text here.
* Limits (bytes, rows, characters per field) are enforced before any row is used, never by truncation.
* Every exported cell that a spreadsheet could treat as a formula is neutralised with a leading quote.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

HEADER = ["external_id", "format", "asset_names", "caption", "hashtags", "local_date", "local_time", "timezone",
          "utc_offset"]
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\uff1d", "\uff0b", "\uff0d", "\uff20")


class CsvRejected(Exception):
    """The file as a whole cannot be read (no row-level result is possible)."""

    def __init__(self, code: str, message: str, fix: str, *, line: int | None = None, too_large: bool = False):
        super().__init__(message)
        self.code, self.message, self.fix, self.line, self.too_large = code, message, fix, line, too_large


@dataclass
class RawRow:
    row: int                  # 1-based data row (the header is row 0)
    line: int                 # physical line where the record starts (header is line 1)
    values: dict[str, str]
    problems: list[tuple[str, str, str, str]] = field(default_factory=list)  # (code, field, message, fix)


@dataclass
class Parsed:
    rows: list[RawRow]
    blank_lines: int
    bom: bool


def parse(text: str, *, max_bytes: int, max_rows: int, max_field_chars: int) -> Parsed:
    size = len(text.encode("utf-8"))
    if size > max_bytes:
        raise CsvRejected("file_too_large", f"The file is {size} bytes; the limit is {max_bytes}.",
                          "Split the month into smaller files.", too_large=True)
    bom = text.startswith("\ufeff")
    if bom:
        text = text[1:]
    if "\x00" in text:
        raise CsvRejected("malformed_csv", "The file contains NUL bytes; it is not a text CSV.",
                          "Export the sheet again as CSV UTF-8.")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader, None)
    except csv.Error as e:
        raise CsvRejected("malformed_csv", f"The header line cannot be read: {e}.", "Export again as CSV UTF-8.",
                          line=1) from None
    if header is None:
        raise CsvRejected("empty_file", "The file is empty.", "Download the template and fill it in.")
    if header != HEADER:
        raise CsvRejected("header_mismatch", "The header does not match the template exactly.",
                          "The first line must be: " + ",".join(HEADER), line=1)
    rows: list[RawRow] = []
    blank = 0
    while True:
        start = reader.line_num + 1
        try:
            rec = next(reader)
        except StopIteration:
            break
        except csv.Error as e:
            raise CsvRejected("malformed_csv", f"Line {start} cannot be read: {e}.",
                              "Check for an unclosed quote; quotes inside a cell are written twice (\"\").",
                              line=start) from None
        if rec == [] or rec == [""]:
            blank += 1
            continue
        if len(rows) >= max_rows:
            raise CsvRejected("too_many_rows", f"The file has more than {max_rows} rows.",
                              "Split it into smaller files.", line=start, too_large=True)
        r = RawRow(row=len(rows) + 1, line=start, values={})
        if len(rec) != len(HEADER):
            r.problems.append(("wrong_field_count", "row", f"This row has {len(rec)} cells; {len(HEADER)} are "
                               "expected.", "Quote any cell that contains a comma or a line break."))
        for i, name in enumerate(HEADER):
            v = rec[i] if i < len(rec) else ""
            if len(v) > max_field_chars:
                r.problems.append(("field_too_long", name, f"{name} has {len(v)} characters; the limit is "
                                   f"{max_field_chars}.", "Shorten it; nothing is cut automatically."))
            r.values[name] = v
        rows.append(r)
    return Parsed(rows=rows, blank_lines=blank, bom=bom)


def formula_like(value: str) -> bool:
    return value.startswith(FORMULA_PREFIXES)


def safe_cell(value) -> str:
    s = "" if value is None else str(value)
    return "'" + s if formula_like(s) else s


def write(rows: list[list]) -> str:
    """CSV text with every cell neutralised (UTF-8 BOM so spreadsheets read Unicode correctly)."""
    buf = io.StringIO(newline="")
    w = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    for r in rows:
        w.writerow([safe_cell(c) for c in r])
    return "\ufeff" + buf.getvalue()


TEMPLATE_ROWS = [
    ["acme-2027-01-01", "IMAGE", "beans.jpg", "New roast, same beans.", "#coffee #roastery", "2027-01-01", "09:00",
     "Europe/London", ""],
    ["acme-2027-01-02", "CAROUSEL", "cup-1.jpg|cup-2.jpg|cup-3.jpg", "Three cups, one morning.\nSwipe →",
     "#coffee", "2027-01-02", "09:00", "Europe/London", ""],
]


def template() -> str:
    return write([HEADER, *TEMPLATE_ROWS])
