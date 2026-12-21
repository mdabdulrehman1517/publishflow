"""Heartbeats, schema readiness and the safe status summary (ids, counters and reason codes only).

Used by the role loops, the Compose health checks (``flipos dispatch-health``), the operator CLI
(``flipos dispatch-status``) and the client-scoped API status. Nothing here needs Redis: a dead broker
shows up as relay failures and a growing outbox, while drafts and scheduling keep working.
"""

from __future__ import annotations

import contextlib
import socket
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models import (
    DispatchAction,
    DispatchDelivery,
    DispatchExecution,
    DispatchHeartbeat,
    DispatchOutbox,
    DispatchPause,
    ScheduledPost,
)
from ..settings import get_settings
from . import clock

EXPECTED_HEAD = "0008"
COMPONENTS = ("sweep", "relay", "watchdog", "worker")


def instance_name(component: str) -> str:
    return f"{component}:{socket.gethostname()}"[:80]


def beat(db_factory, component: str, state: str, details: dict | None = None, instance: str | None = None) -> None:
    with db_factory() as db:
        now = clock.db_time(db)
        stmt = pg_insert(DispatchHeartbeat).values(component=component, instance=instance or instance_name(component),
                                                   state=state[:40], details=details or {}, seen_at=now)
        db.execute(stmt.on_conflict_do_update(index_elements=["component", "instance"],
                                              set_={"state": stmt.excluded.state, "details": stmt.excluded.details,
                                                    "seen_at": now}))
        db.commit()
    if instance is None:
        _touch_beat_file(component)


def beat_file(component: str) -> Path:
    """Local marker refreshed after every COMMITTED heartbeat of this process. The Compose health check
    compares its age with this container's own clock (no cross-container clock comparison) instead of
    starting a Python interpreter every 10 s, which takes longer than the check timeout on 0.5 CPU."""
    return Path(tempfile.gettempdir()) / f"flipos-dispatch-{component}.beat"


def _touch_beat_file(component: str) -> None:
    with contextlib.suppress(OSError):
        beat_file(component).touch()


def schema_ready(db: Session) -> bool:
    try:
        return db.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == EXPECTED_HEAD
    except Exception:
        db.rollback()
        return False


def _age(now, t):
    return None if t is None else round((now - t).total_seconds(), 1)


def summary(db: Session, client_id: uuid.UUID | None = None) -> dict:
    """Backlog and health. With ``client_id`` everything is scoped to that client (API use)."""
    s = get_settings()
    now = clock.db_time(db)

    def scoped(q, col):
        return q.where(col == client_id) if client_id else q

    posts = dict(db.execute(scoped(select(ScheduledPost.status, func.count()), ScheduledPost.client_id)
                            .group_by(ScheduledPost.status)).all())
    oldest_due = db.execute(scoped(select(func.min(ScheduledPost.scheduled_at)).where(
        ScheduledPost.status.in_(("PENDING", "QUEUED", "PREPARING", "PREPARED", "RETRY_WAIT")),
        ScheduledPost.scheduled_at <= now), ScheduledPost.client_id)).scalar_one()
    actions = dict(db.execute(scoped(select(DispatchAction.status, func.count()), DispatchAction.client_id)
                              .group_by(DispatchAction.status)).all())
    expired = db.execute(scoped(select(func.count()).select_from(DispatchAction).where(
        DispatchAction.status == "CLAIMED", DispatchAction.lease_expires_at < now), DispatchAction.client_id)).scalar_one()
    outbox = dict(db.execute(scoped(select(DispatchOutbox.status, func.count()), DispatchOutbox.client_id)
                             .group_by(DispatchOutbox.status)).all())
    oldest_unsent = db.execute(scoped(select(func.min(DispatchOutbox.created_at)).where(
        DispatchOutbox.status.in_(("PENDING", "LEASED"))), DispatchOutbox.client_id)).scalar_one()
    received = db.execute(scoped(select(func.count()).select_from(DispatchDelivery),
                                 DispatchDelivery.client_id)).scalar_one()
    completions = dict(db.execute(scoped(select(DispatchExecution.step, func.count()), DispatchExecution.client_id)
                                  .group_by(DispatchExecution.step)).all())
    pauses = [{"scope": p.scope, "since": p.created_at.isoformat(), "account": p.target_account_id}
              for p in db.execute(select(DispatchPause).where(DispatchPause.released_at.is_(None))
                                  .where((DispatchPause.client_id == client_id) | (DispatchPause.scope == "GLOBAL")
                                         if client_id else text("true"))).scalars()]
    beats = [{"component": b.component, "state": b.state, "age_s": _age(now, b.seen_at),
              **({"instance": b.instance, "details": b.details} if client_id is None else {})}
             for b in db.execute(select(DispatchHeartbeat).order_by(DispatchHeartbeat.component,
                                                                    DispatchHeartbeat.instance)).scalars()]
    return {
        "simulation_only": s.publish_target != "live", "publishing_disabled": not s.live_publishing_enabled,
        "dispatch_enabled": s.dispatch_enabled, "config_problem": s.dispatch_config_problem(),
        "posts_by_status": posts, "oldest_due_age_s": _age(now, oldest_due),
        "actions_by_status": actions, "expired_claims": expired,
        "outbox_by_status": outbox, "oldest_unsent_outbox_age_s": _age(now, oldest_unsent),
        "messages_received": received, "logical_completions": completions,
        "missed": posts.get("MISSED", 0), "blocked": posts.get("BLOCKED_AUTH", 0),
        "needs_review": posts.get("NEEDS_REVIEW", 0), "retry_wait": posts.get("RETRY_WAIT", 0),
        "reconciliation_required": posts.get("PUBLISHING", 0) + posts.get("UNKNOWN_PUBLISH", 0),
        "published": posts.get("PUBLISHED", 0),
        "pauses": pauses, "components": beats,
    }


def component_ok(db: Session, component: str, max_age_s: float) -> bool:
    now = clock.db_time(db)
    seen = db.execute(select(func.max(DispatchHeartbeat.seen_at)).where(
        DispatchHeartbeat.component == component, DispatchHeartbeat.instance == instance_name(component))).scalar_one()
    return seen is not None and now - seen <= timedelta(seconds=max_age_s)
