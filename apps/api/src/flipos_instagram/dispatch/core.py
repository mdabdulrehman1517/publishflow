"""Shared dispatch rules: pause gates, lead times, deadlines, backoff, post transitions and audit.

Lock protocol (one canonical order everywhere, so no two paths can wait on each other in a cycle):
  1. pause gate: ``pg_advisory_xact_lock_shared`` on the GLOBAL key and on the post's CLIENT key
     (namespace 727005). Pause/resume writers take the same keys EXCLUSIVELY and lock nothing else, so a
     pause either commits before a gated transaction reads the pause table or waits for it to finish;
  2. the scheduled_posts row ``FOR UPDATE`` (background scanners use ``SKIP LOCKED``);
  3. the destination connection ``FOR SHARE``;
  4. the dispatch_actions row(s) ``FOR UPDATE``;
  5. ``clock_timestamp()`` is read only after the locks are held.
User transitions take ``lock_client`` (727003), then the post row, then the connection, then supersede the
post's actions: the same post -> connection -> action suffix. The dispatcher never takes 727003, and user
paths never take 727005.
"""

from __future__ import annotations

import random
import uuid
from datetime import datetime, timedelta

from sqlalchemy import and_, func, insert, or_, select, text, update
from sqlalchemy.orm import Session

from ..domain.states import PostStatus, find_transition
from ..models import (
    ClientAccount,
    DispatchAction,
    DispatchOutbox,
    DispatchPause,
    InstagramConnection,
    PublishAuditLog,
    ScheduledPost,
)
from ..scheduling import eligibility
from ..settings import get_settings

PAUSE_LOCK_NS = 727_005
# Possibly-sent provider states are quarantined: no scheduling path ever re-drives such a post or its
# actions, whatever their age, lease or delivery count. Prompt 6: only RECONCILE (read-only provider reads,
# see dispatch/publisher.py) and the recording of the one send's own outcome may move them.
QUARANTINED = frozenset({"PUBLISHING", "UNKNOWN_PUBLISH", "PUBLISHED_ID_PENDING"})
GLOBAL_KEY = 0


def lead_seconds(fmt: str | None) -> int:
    s = get_settings()
    if fmt == "REEL":
        return s.dispatch_prepare_lead_video
    if fmt == "CAROUSEL":
        return s.dispatch_prepare_lead_carousel
    return s.dispatch_prepare_lead_image


def max_lead() -> int:
    s = get_settings()
    return max(s.dispatch_prepare_lead_image, s.dispatch_prepare_lead_carousel, s.dispatch_prepare_lead_video)


def prepare_at(post: ScheduledPost) -> datetime:
    return post.scheduled_at - timedelta(seconds=lead_seconds(post.format))


def deadline(post: ScheduledPost) -> datetime:
    """Inclusive: a handoff at exactly due + grace is allowed; anything later is MISSED."""
    return post.scheduled_at + timedelta(seconds=get_settings().dispatch_late_grace_seconds)


def backoff(n: int) -> timedelta:
    """Bounded exponential backoff with full jitter; always at least 1 s so nothing hot-loops."""
    s = get_settings()
    cap = min(s.dispatch_backoff_max_seconds, s.dispatch_backoff_base_seconds * (2 ** max(0, n - 1)))
    return timedelta(seconds=max(1.0, random.uniform(cap / 2, cap) if cap > 0 else 1.0))


# ---------------------------------------------------------------------------------------------- pauses
def client_key(db: Session, client_id: uuid.UUID) -> int:
    return db.execute(text("SELECT hashtext(:c)"), {"c": str(client_id)}).scalar_one()


def lock_pause_gate(db: Session, client_id: uuid.UUID, *, exclusive: bool = False) -> None:
    fn = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    db.execute(text(f"SELECT {fn}(:ns, :k)"), {"ns": PAUSE_LOCK_NS, "k": GLOBAL_KEY})
    db.execute(text(f"SELECT {fn}(:ns, hashtext(:c))"), {"ns": PAUSE_LOCK_NS, "c": str(client_id)})


def lock_global_gate(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:ns, :k)"), {"ns": PAUSE_LOCK_NS, "k": GLOBAL_KEY})


def pause_reason(db: Session, post: ScheduledPost) -> str | None:
    """'paused_global' | 'paused_client' | 'paused_account' | None for this post's destination."""
    rows = db.execute(select(DispatchPause.scope).where(
        DispatchPause.released_at.is_(None),
        or_(DispatchPause.scope == "GLOBAL",
            and_(DispatchPause.scope == "CLIENT", DispatchPause.client_id == post.client_id),
            and_(DispatchPause.scope == "ACCOUNT", DispatchPause.client_id == post.client_id,
                 DispatchPause.target_environment == post.target_environment,
                 DispatchPause.target_account_id == post.target_account_id)))).scalars().all()
    for scope in ("GLOBAL", "CLIENT", "ACCOUNT"):
        if scope in rows:
            return f"paused_{scope.lower()}"
    return None


# ------------------------------------------------------------------------------------------ eligibility
STEP_STATUSES = {
    # (step, phase) -> post statuses the step may act on
    ("PREPARE", "sweep"): ("PENDING",),
    ("PREPARE", "claim"): ("QUEUED", "PREPARING"),    # PREPARING: taking over an expired claim
    ("PREPARE", "complete"): ("PREPARING",),
    ("HANDOFF", "sweep"): ("PREPARED",),
    ("HANDOFF", "claim"): ("PREPARED",),
    ("HANDOFF", "complete"): ("PREPARED",),
    # Prompt 6 provider work (simulated publishing). Containers may be built once the post is prepared
    # (before the due instant); the final publish only from AWAITING_PUBLISHER at/after the due instant.
    # RECONCILE never uses this predicate: it only reads, and only for posts held after an intent.
    **{(step, phase): ("PREPARED", "AWAITING_PUBLISHER")
       for step in ("CREATE_CONTAINER", "POLL_CONTAINER") for phase in ("sweep", "claim", "complete")},
    **{("PUBLISH", phase): ("AWAITING_PUBLISHER",) for phase in ("sweep", "claim", "complete")},
}


def gate_at(post: ScheduledPost, step: str) -> datetime:
    """Earliest instant a step may act: preparation work from prepare_at, the handoff and the final
    publish only from the DATABASE due instant."""
    return prepare_at(post) if step in ("PREPARE", "CREATE_CONTAINER", "POLL_CONTAINER") else post.scheduled_at


def task_of(action: DispatchAction) -> eligibility.DispatchTask:
    return eligibility.DispatchTask(action.post_id, action.revision_no, action.schedule_generation,
                                    action.connection_generation)


def check(db: Session, post: ScheduledPost, conn: InstagramConnection | None, task: eligibility.DispatchTask, *,
          step: str, phase: str, now: datetime) -> eligibility.Eligibility:
    """The Phase 4 predicate, adapted per step: preparation may start at prepare_at, the handoff only at
    the DATABASE due instant; both stop at the lateness deadline; the destination must belong to the
    configured provider mode."""
    s = get_settings()
    requires_approval = db.execute(select(ClientAccount.requires_approval).where(
        ClientAccount.id == post.client_id)).scalar_one()
    if post.scheduled_at is None:
        return eligibility.Eligibility(False, "schedule_incomplete")
    gate = gate_at(post, step)
    result = eligibility.evaluate(post, conn, task, now=now, requires_approval=requires_approval,
                                  live_publishing_enabled=s.live_publishing_enabled,
                                  statuses=STEP_STATUSES[(step, phase)], gate_at=gate, deadline=deadline(post),
                                  provider_mode=s.instagram_provider_mode)
    if conn is not None and conn.environment == "live" and (result.eligible or result.reason == "not_due") \
            and conn.provider_account_id not in s.live_approved_account_ids:
        return eligibility.Eligibility(False, "destination_not_approved")   # company allowlist, re-read at every step
    return eligibility.refine(result, conn)


def destination(db: Session, post: ScheduledPost, *, share: bool = True) -> InstagramConnection | None:
    if post.target_connection_id is None:
        return None
    q = select(InstagramConnection).where(InstagramConnection.id == post.target_connection_id,
                                          InstagramConnection.client_id == post.client_id)
    if share:
        q = q.with_for_update(read=True)
    return db.execute(q.execution_options(populate_existing=True)).scalar_one_or_none()


# ------------------------------------------------------------------------------------------ transitions
def audit(db: Session, post: ScheduledPost, event: str, *, from_status: str | None, to_status: str | None,
          details: dict | None = None) -> None:
    db.execute(insert(PublishAuditLog).values(
        client_id=post.client_id, post_id=post.id, actor_type="SYSTEM", actor_user_id=None, event_type=event,
        from_status=from_status, to_status=to_status, revision_no=post.current_revision_no,
        details=details or {}))


def move(db: Session, post: ScheduledPost, action: str, *, event: str | None = None, details: dict | None = None,
         **values) -> ScheduledPost | None:
    """Apply a SYSTEM transition from the shared table (refuses anything the table does not allow)
    with a conditional update on the status AND schedule generation it was decided for."""
    t = find_transition(PostStatus(post.status), action)
    if t is None or t.actor != "system":
        raise RuntimeError(f"system transition {action!r} not allowed from {post.status}")
    updated = db.execute(update(ScheduledPost).where(
        ScheduledPost.id == post.id, ScheduledPost.client_id == post.client_id,
        ScheduledPost.status == post.status, ScheduledPost.generation == post.generation,
    ).values(status=t.target.value, updated_at=func.now(), **values).returning(ScheduledPost)).scalar_one_or_none()
    if updated is not None:
        audit(db, updated, event or f"dispatch.{action}", from_status=post.status, to_status=t.target.value,
              details={"schedule_generation": post.generation, **(details or {})})
    return updated


def supersede_open_actions(db: Session, post_id: uuid.UUID, client_id: uuid.UUID, reason: str,
                           *, keep_generation: int | None = None) -> int:
    """Close every open action of the post (all of them, or those of other generations). Called in the
    SAME transaction as a user edit/reschedule/cancel or a system MISS/BLOCK, so a queued message for
    the old state finds a closed action and exits without effect."""
    q = update(DispatchAction).where(DispatchAction.post_id == post_id, DispatchAction.client_id == client_id,
                                     DispatchAction.status.in_(("QUEUED", "CLAIMED", "RETRY_WAIT")))
    if keep_generation is not None:
        q = q.where(DispatchAction.schedule_generation != keep_generation)
    res = db.execute(q.values(status="SUPERSEDED", last_error_code=reason[:48], lease_owner=None,
                              lease_expires_at=None, updated_at=func.now()))
    return res.rowcount or 0


def lock_post_then_action(db: Session, action_id: uuid.UUID) -> tuple[ScheduledPost | None, DispatchAction | None]:
    """Background scanners (sweep retry pass, watchdog) pick candidate action ids WITHOUT locks, then lock
    in the canonical order post -> action, skipping rows someone else holds (they retry next tick)."""
    peek = db.execute(select(DispatchAction.post_id, DispatchAction.client_id)
                      .where(DispatchAction.id == action_id)).first()
    if peek is None:
        return None, None
    post = db.execute(select(ScheduledPost).where(ScheduledPost.id == peek.post_id,
                                                  ScheduledPost.client_id == peek.client_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True)).scalar_one_or_none()
    if post is None:
        return None, None
    action = db.execute(select(DispatchAction).where(DispatchAction.id == action_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True)
                        ).scalar_one_or_none()
    return post, action


def arm(db: Session, action: DispatchAction, *, at: datetime | None = None) -> None:
    """Announce the action's CURRENT delivery sequence through the outbox (same transaction)."""
    from . import clock
    # Always explicit, from the dispatcher's one clock (never the column's now() default).
    db.execute(insert(DispatchOutbox).values(client_id=action.client_id, action_id=action.id,
                                             delivery_seq=action.delivery_seq,
                                             next_attempt_at=at if at is not None else clock.db_time(db)))
