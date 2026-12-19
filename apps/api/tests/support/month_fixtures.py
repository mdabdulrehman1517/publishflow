"""Synthetic monthly-import fixtures (no app imports): one row per day of a month, row 5 a 3-item
carousel, plus a broken variant (one missing file) and a changed-payload variant (one existing id with
new words). Used by the API tests (January 2027 with a frozen clock) and by scripts/e2e-schedule.sh
(the real next month, generated inside the api image)."""

from __future__ import annotations

import calendar
import csv
import io
import json
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HEADER = ["external_id", "format", "asset_names", "caption", "hashtags", "local_date", "local_time", "timezone",
          "utc_offset"]
FILES = ["beans-1.jpg", "beans-2.jpg", "beans-3.jpg", "beans-4.jpg", "cup-1.jpg", "cup-2.jpg", "cup-3.jpg"]
CAROUSEL_ROW = 5
BROKEN_ROW = 17
CHANGED_ROW = 6


def month_rows(year: int, month: int, *, missing_row: int | None = None, changed_row: int | None = None,
               tz: str = "Europe/London", prefix: str = "acme") -> list[list[str]]:
    days = calendar.monthrange(year, month)[1]
    rows = []
    for d in range(1, days + 1):
        ext = f"{prefix}-{year}-{month:02d}-{d:02d}"
        day = f"{year}-{month:02d}-{d:02d}"
        if d == CAROUSEL_ROW:
            rows.append([ext, "CAROUSEL", "cup-1.jpg|cup-2.jpg|cup-3.jpg", f"Day {d}: three cups, one morning.",
                         "#coffee #carousel", day, "09:00", tz, ""])
            continue
        name = "missing-photo.jpg" if d == missing_row else f"beans-{d % 4 + 1}.jpg"
        words = f"Day {d}, new words." if d == changed_row else f"Day {d} at the roastery."
        rows.append([ext, "IMAGE", name, words, "#coffee", day, "09:00", tz, ""])
    return rows


def to_csv(rows: list[list[str]], header: list[str] = HEADER, bom: bool = False) -> str:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    w.writerows(rows)
    return ("\ufeff" if bom else "") + buf.getvalue()


def next_month(now: datetime, tz: str = "Europe/London") -> tuple[int, int]:
    local = now.astimezone(ZoneInfo(tz))
    return (local.year + 1, 1) if local.month == 12 else (local.year, local.month + 1)


def export(out: Path, now: datetime | None = None) -> dict:
    """Write the images and the three CSV variants for the month after ``now``; return a summary."""
    from tests.support.media_fixtures import jpeg

    out.mkdir(parents=True, exist_ok=True)
    for i, name in enumerate(FILES):
        (out / name).write_bytes(jpeg(1080, 1080, color=(20 + 31 * i % 230, 80 + 13 * i % 150, 40)))
    y, m = next_month(now or datetime.now(UTC))
    (out / "month.csv").write_text(to_csv(month_rows(y, m)), encoding="utf-8", newline="")
    (out / "broken.csv").write_text(to_csv(month_rows(y, m, missing_row=BROKEN_ROW)), encoding="utf-8", newline="")
    (out / "changed.csv").write_text(to_csv(month_rows(y, m, changed_row=CHANGED_ROW)), encoding="utf-8",
                                     newline="")
    summary = {"month": f"{y}-{m:02d}", "days": calendar.monthrange(y, m)[1], "broken_row": BROKEN_ROW,
               "changed_row": CHANGED_ROW, "carousel_row": CAROUSEL_ROW, "files": FILES, "timezone": "Europe/London"}
    (out / "month.json").write_text(json.dumps(summary), encoding="utf-8")
    return summary
