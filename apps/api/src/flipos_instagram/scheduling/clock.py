"""Time sources for scheduling, injectable in tests.

``now()`` is the application clock (previews, display). ``db_now(db)`` is the DATABASE clock and is
what final commits and approvals compare against, read AFTER the relevant locks are held. Tests that
need fixed instants replace these two functions; production never does.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session


def now() -> datetime:
    return datetime.now(UTC)


def db_now(db: Session) -> datetime:
    return db.execute(select(func.now())).scalar_one()
