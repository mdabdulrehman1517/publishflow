"""Periodic connection health for the configured provider (simulated or live), using the existing Prompt 2
service (``services.connections.check_health``): bounded retries for temporary failures (connection
TEMP_UNAVAILABLE: scheduled work waits, nothing fails blindly); a CONFIRMED revocation moves the
connection to NEEDS_REAUTH with a new generation (scheduled work then blocks as BLOCKED_AUTH). Every
write is generation-guarded and serialized per client by the service itself.

Renewal is deliberately NOT periodic: a renewal bumps the connection generation, and by the Prompt 4 rule
any generation change requires a new review of every schedule bound to it. The live adapter has no refresh:
publishing uses a Page token, and an expired or revoked authorization needs a new sign-in. See docs/instagram/dispatch.md.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import or_, select

from ..errors import AppError
from ..models import InstagramConnection
from ..settings import get_settings
from . import clock

log = logging.getLogger("flipos.dispatch.health")
BATCH = 20


def run_once(db_factory, *, sleep=None) -> dict:
    s = get_settings()
    if s.instagram_provider_mode == "disabled":
        return {"skipped": "provider_disabled"}
    from ..services import connections
    with db_factory() as db:
        now = clock.db_time(db)
        due = now - timedelta(seconds=s.dispatch_health_interval)
        clients = list(db.execute(select(InstagramConnection.client_id).where(
            InstagramConnection.environment == s.instagram_provider_mode,
            InstagramConnection.status.in_(("ACTIVE", "TEMP_UNAVAILABLE")),
            or_(InstagramConnection.last_health_at.is_(None), InstagramConnection.last_health_at < due))
            .order_by(InstagramConnection.last_health_at.nulls_first()).limit(BATCH)).scalars())
        db.rollback()
    out: dict = {}
    for cid in clients:
        with db_factory() as db:
            try:
                kw = {"sleep": sleep} if sleep else {}
                r = connections.check_health(db, cid, None, **kw)
                key = r.status
            except AppError as e:
                db.rollback()
                key = f"skipped:{e.code}"
            except Exception as e:
                db.rollback()
                key = f"error:{type(e).__name__}"
                log.warning("connection health error=%s", type(e).__name__)
        out[key] = out.get(key, 0) + 1
    return out
