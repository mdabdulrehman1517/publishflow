"""One clock for media code, so tests can move time (delivery expiry, URL expiry, leases)."""

from __future__ import annotations

from datetime import UTC, datetime


def now() -> datetime:
    return datetime.now(UTC)
