"""Wall-clock time -> UTC instant, resolved on the server with the IANA database (``zoneinfo``).

Rules (Prompt 4, see docs/instagram/scheduling.md):
* Dates are ``YYYY-MM-DD``, times ``HH:MM`` (24 h), zones IANA names, offsets optional ``±HH:MM``.
* A wall time that does not exist (spring-forward gap) is REJECTED, never shifted.
* A wall time that exists twice (fall-back overlap) needs an explicit offset naming which one.
* An explicit offset must be one the zone really has at that wall time, else it is rejected.
* Every accepted result round-trips: UTC -> zone gives back exactly the wall time entered.
Changing the display zone later never moves the stored instant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}$")
OFFSET_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")
RULES_VERSION = "sched-v1"


@dataclass(frozen=True)
class Resolved:
    utc: datetime              # aware, UTC
    wall: datetime             # naive, as entered
    tz_name: str
    offset_minutes: int

    @property
    def offset_text(self) -> str:
        return format_offset(self.offset_minutes)


@dataclass
class TimeProblem(Exception):
    code: str
    field: str
    message: str
    fix: str
    options: list[str] = field(default_factory=list)


def format_offset(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    m = abs(minutes)
    return f"{sign}{m // 60:02d}:{m % 60:02d}"


def parse_offset(text: str) -> int:
    m = OFFSET_RE.match(text)
    if not m:
        raise TimeProblem("invalid_offset", "utc_offset", f"'{text}' is not an offset like +01:00.",
                          "Write the offset as ±HH:MM, or leave it empty.")
    hours, minutes = int(m.group(2)), int(m.group(3))
    if hours > 14 or minutes >= 60 or (hours == 14 and minutes):
        raise TimeProblem("invalid_offset", "utc_offset", f"'{text}' is outside the real range of offsets.",
                          "Use an offset between -12:00 and +14:00.")
    total = hours * 60 + minutes
    return -total if m.group(1) == "-" else total


_ZONES: frozenset[str] | None = None


def zone(name: str) -> ZoneInfo:
    global _ZONES
    if _ZONES is None:
        _ZONES = frozenset(available_timezones())
    if not name or name not in _ZONES:  # also rejects paths and "localtime"-style names
        raise TimeProblem("unknown_timezone", "timezone", f"'{name}' is not a known IANA time zone.",
                          "Use a zone name such as Europe/London or Asia/Kolkata.")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise TimeProblem("unknown_timezone", "timezone", f"'{name}' is not a known IANA time zone.",
                          "Use a zone name such as Europe/London or Asia/Kolkata.") from None


def parse_wall(local_date: str, local_time: str) -> datetime:
    if not DATE_RE.match(local_date or ""):
        raise TimeProblem("invalid_date", "local_date", f"'{local_date}' is not a date like 2027-01-31.",
                          "Write the date as YYYY-MM-DD.")
    try:
        d = date.fromisoformat(local_date)
    except ValueError:
        raise TimeProblem("invalid_date", "local_date", f"{local_date} does not exist in the calendar.",
                          "Check the day of the month (and leap years).") from None
    if not TIME_RE.match(local_time or ""):
        raise TimeProblem("invalid_time", "local_time", f"'{local_time}' is not a time like 09:30.",
                          "Write the time as HH:MM (24-hour).")
    hh, mm = int(local_time[:2]), int(local_time[3:])
    if hh > 23 or mm > 59:
        raise TimeProblem("invalid_time", "local_time", f"{local_time} is not a valid time of day.",
                          "Use 00:00 to 23:59.")
    return datetime.combine(d, time(hh, mm))


def _candidates(wall: datetime, tz: ZoneInfo) -> list[tuple[datetime, int]]:
    """Every UTC instant whose local time in ``tz`` is exactly ``wall`` (0, 1 or 2 of them)."""
    out: dict[datetime, int] = {}
    for fold in (0, 1):
        aware = wall.replace(tzinfo=tz, fold=fold)
        utc = aware.astimezone(UTC)
        back = utc.astimezone(tz)
        if back.replace(tzinfo=None) == wall:  # the UTC round trip must give the same wall time
            off = back.utcoffset()
            assert off is not None
            out[utc] = int(off.total_seconds() // 60)
    return sorted(out.items())


def resolve(local_date: str, local_time: str, tz_name: str, utc_offset: str | None = None) -> Resolved:
    wall = parse_wall(local_date, local_time)
    tz = zone(tz_name)
    wanted = parse_offset(utc_offset) if utc_offset else None
    cands = _candidates(wall, tz)
    if not cands:
        raise TimeProblem("nonexistent_local_time", "local_time",
                          f"{local_date} {local_time} does not exist in {tz_name} (the clocks skip it).",
                          "Choose a time outside the skipped hour; nothing was shifted automatically.")
    if wanted is not None:
        for utc, off in cands:
            if off == wanted:
                return Resolved(utc, wall, tz_name, off)
        have = ", ".join(format_offset(o) for _, o in cands)
        raise TimeProblem("offset_mismatch", "utc_offset",
                          f"{tz_name} is at {have} on {local_date} {local_time}, not {format_offset(wanted)}.",
                          f"Use {have} or leave the offset empty.", [format_offset(o) for _, o in cands])
    if len(cands) > 1:
        opts = [format_offset(o) for _, o in cands]
        raise TimeProblem("ambiguous_local_time", "utc_offset",
                          f"{local_date} {local_time} happens twice in {tz_name} ({' and '.join(opts)}).",
                          f"Add utc_offset {' or '.join(opts)} to say which one.", opts)
    utc, off = cands[0]
    return Resolved(utc, wall, tz_name, off)


def local_view(utc: datetime, tz_name: str) -> dict:
    """How a stored instant looks in a display zone (never changes the instant)."""
    loc = utc.astimezone(zone(tz_name))
    off = loc.utcoffset()
    assert off is not None
    return {"local_date": loc.date().isoformat(), "local_time": loc.strftime("%H:%M"), "timezone": tz_name,
            "utc_offset": format_offset(int(off.total_seconds() // 60)),
            "utc": utc.astimezone(UTC).isoformat().replace("+00:00", "Z")}


def _first_instant_at_or_after(wall: datetime, tz: ZoneInfo) -> datetime:
    cands = _candidates(wall, tz)
    if cands:
        return cands[0][0]
    # Midnight inside a gap: the first instant whose local time is >= wall is the transition itself,
    # which is what fold=0 gives for a gap that starts exactly at the wall time.
    return wall.replace(tzinfo=tz, fold=0).astimezone(UTC)


def month_bounds(year: int, month: int, tz_name: str) -> tuple[datetime, datetime]:
    """Half-open UTC interval [start, end) covering one local calendar month in ``tz_name``."""
    if not (1 <= month <= 12 and 1900 <= year <= 9999):
        raise TimeProblem("invalid_month", "month", f"{year:04d}-{month:02d} is not a valid month.",
                          "Use YYYY-MM.")
    tz = zone(tz_name)
    start = datetime(year, month, 1)
    nxt = datetime(year + (month == 12), 1 if month == 12 else month + 1, 1)
    return _first_instant_at_or_after(start, tz), _first_instant_at_or_after(nxt, tz)


def minutes_between(a: datetime, b: datetime) -> float:
    return (b - a) / timedelta(minutes=1)
