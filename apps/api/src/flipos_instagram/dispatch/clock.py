"""The dispatcher's only clock: PostgreSQL's ``clock_timestamp()``.

Not ``now()``: that is the transaction START time, which can be long before a lock was finally granted.
Every due, deadline and lease decision re-reads this AFTER its locks are held. A worker's local clock
(``time.time()``, ``datetime.now()``) is never consulted for a gate, so a fast local clock cannot open
one. Tests that need a controlled instant replace ``db_time`` in-process; production never does.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session


def db_time(db: Session) -> datetime:
    return db.execute(text("SELECT clock_timestamp()")).scalar_one()
