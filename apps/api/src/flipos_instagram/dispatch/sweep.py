"""The sweep: short, bounded, indexed passes that turn due work into durable actions + outbox rows.

Each pass is a QUEUE CLAIM, not a snapshot: it locks a bounded, deterministic (due order, then id) and
per-client-fair batch with ``FOR UPDATE SKIP LOCKED``, re-reads database time after the locks, re-checks
eligibility, and in ONE transaction writes the action, its outbox row and the post's new state. It never
talks to Redis. Parallel or duplicated sweeps are safe: a row locked by one is skipped by the other, and
the logical action is unique per (post, revision, schedule generation, step).

Passes, in order: missed (deadline) -> preparation -> handoff -> retry re-arm -> publish planning (Prompt 6,
simulated publishing only; see dispatch/publisher.py).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..domain.states import UNSENT_STATUSES
from ..models import DispatchAction, ScheduledPost
from ..scheduling import eligibility
from ..settings import get_settings
from . import clock, core, faults

log = logging.getLogger("flipos.dispatch.sweep")


@dataclass
class SweepResult:
    missed: int = 0
    queued: int = 0
    handoffs_queued: int = 0
    retries_rearmed: int = 0
    blocked: int = 0
    review: int = 0
    paused: int = 0
    waiting: int = 0
    stale: int = 0
    publish_planned: int = 0
    reasons: dict = field(default_factory=dict)

    def note(self, reason: str) -> None:
        self.reasons[reason] = self.reasons.get(reason, 0) + 1

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v}


def _fair_ids(db: Session, where, order_col, *, batch: int, per_client: int):
    """Ids of up to ``batch`` candidates, at most ``per_client`` per client, in due order."""
    ranked = (select(ScheduledPost.id, order_col.label("o"),
                     func.row_number().over(partition_by=ScheduledPost.client_id,
                                            order_by=(order_col, ScheduledPost.id)).label("rn"))
              .where(*where).subquery())
    return (select(ranked.c.id).where(ranked.c.rn <= per_client).order_by(ranked.c.o, ranked.c.id).limit(batch))


def _lock_batch(db: Session, ids_q) -> list[ScheduledPost]:
    return list(db.execute(
        select(ScheduledPost).where(ScheduledPost.id.in_(ids_q))
        .order_by(ScheduledPost.scheduled_at, ScheduledPost.id)
        .with_for_update(skip_locked=True).execution_options(populate_existing=True)).scalars())


def _block_or_review(db: Session, post: ScheduledPost, reason: str, res: SweepResult) -> None:
    if reason in eligibility.BLOCK_REASONS:
        if core.move(db, post, "prepare_blocked_auth", event="dispatch.blocked", dispatch_reason=reason[:48],
                     next_action=None, next_action_at=None, details={"reason": reason}):
            core.supersede_open_actions(db, post.id, post.client_id, "blocked")
            res.blocked += 1
    elif reason in eligibility.REVIEW_REASONS:
        action = "retry_needs_review" if post.status == "RETRY_WAIT" else None
        if action and core.move(db, post, action, event="dispatch.needs_review", dispatch_reason=reason[:48],
                                next_action=None, next_action_at=None, details={"reason": reason}):
            res.review += 1
        else:
            db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id)
                       .values(dispatch_reason=reason[:48]))
            res.review += 1


def missed_pass(db: Session, res: SweepResult) -> None:
    """Unsent work whose deadline has passed becomes MISSED (never released late). Quarantined
    statuses (PUBLISHING, UNKNOWN_PUBLISH, PUBLISHED_ID_PENDING) are not in UNSENT_STATUSES and are never
    touched here. AWAITING_PUBLISHER counts only for posts authorized for simulated publishing: a Phase 5
    handoff record (publish_mode NULL) stays exactly as it was."""
    s = get_settings()
    now = clock.db_time(db)
    cutoff = now - timedelta(seconds=s.dispatch_late_grace_seconds)
    ids = _fair_ids(db, [ScheduledPost.status.in_([x.value for x in UNSENT_STATUSES]),
                         (ScheduledPost.status != "AWAITING_PUBLISHER") | ScheduledPost.publish_mode.is_not(None),
                         ScheduledPost.scheduled_at < cutoff],
                    ScheduledPost.scheduled_at, batch=s.dispatch_sweep_batch, per_client=s.dispatch_sweep_batch)
    for post in _lock_batch(db, ids):
        now = clock.db_time(db)  # re-read after the locks
        if post.status not in {x.value for x in UNSENT_STATUSES} or not now > core.deadline(post):
            continue
        if post.status == "AWAITING_PUBLISHER" and post.publish_mode is None:
            continue
        late = round((now - post.scheduled_at).total_seconds(), 3)
        if core.move(db, post, "miss", event="dispatch.missed", dispatch_reason="missed_deadline", missed_at=now,
                     next_action=None, next_action_at=None, lease_owner=None, lease_expires_at=None,
                     **({"publish_next_at": None, "publish_stage": "missed"} if post.publish_mode else {}),
                     details={"late_seconds": late, "grace_seconds": s.dispatch_late_grace_seconds}):
            core.supersede_open_actions(db, post.id, post.client_id, "missed_deadline")
            res.missed += 1


def _new_action(db: Session, post: ScheduledPost, step: str, *, eligible_at, now) -> DispatchAction | None:
    row = db.execute(pg_insert(DispatchAction).values(
        client_id=post.client_id, post_id=post.id, revision_no=post.current_revision_no,
        schedule_generation=post.generation, connection_generation=post.target_connection_generation or 0,
        step=step, status="QUEUED", delivery_seq=1, deliveries=1, due_at=post.scheduled_at, eligible_at=eligible_at,
    ).on_conflict_do_nothing(constraint="uq_dispatch_actions_logical").returning(DispatchAction)).scalar_one_or_none()
    if row is not None:
        core.arm(db, row)
    return row


def _gate(db: Session, post: ScheduledPost, step: str, res: SweepResult):
    """Common per-post decision. Returns the connection if the step may be queued now."""
    reason = core.pause_reason(db, post)
    if reason:
        if post.dispatch_reason != reason:
            db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id).values(dispatch_reason=reason))
        res.paused += 1
        res.note(reason)
        return None
    conn = core.destination(db, post)
    now = clock.db_time(db)
    task = eligibility.task_for(post)
    got = core.check(db, post, conn, task, step=step, phase="sweep", now=now)
    if got.eligible:
        return conn, now
    res.note(got.reason or "?")
    if got.reason in eligibility.WAIT_REASONS:
        res.waiting += 1
        if got.reason != "not_due" and post.dispatch_reason != got.reason:
            db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id).values(dispatch_reason=got.reason))
    elif got.reason == "missed_deadline":
        pass  # the missed pass owns this
    elif got.reason in eligibility.STALE_REASONS:
        res.stale += 1
    else:
        _block_or_review(db, post, got.reason or "unknown", res)
    return None


def prepare_pass(db: Session, res: SweepResult) -> None:
    s = get_settings()
    now = clock.db_time(db)
    horizon = now + timedelta(seconds=core.max_lead())
    ids = _fair_ids(db, [ScheduledPost.status == "PENDING", ScheduledPost.scheduled_at <= horizon],
                    ScheduledPost.scheduled_at, batch=s.dispatch_sweep_batch, per_client=s.dispatch_sweep_per_client)
    for post in _lock_batch(db, ids):
        if post.status != "PENDING":
            continue
        decided = _gate(db, post, "PREPARE", res)
        if decided is None:
            continue
        _conn, now = decided
        action = _new_action(db, post, "PREPARE", eligible_at=core.prepare_at(post), now=now)
        if action is None:
            res.stale += 1
            continue
        if core.move(db, post, "enqueue", event="dispatch.queued", next_action="PREPARE", next_action_at=None,
                     dispatch_reason=None, details={"action_id": str(action.id), "step": "PREPARE"}):
            res.queued += 1


def handoff_pass(db: Session, res: SweepResult) -> None:
    s = get_settings()
    now = clock.db_time(db)
    ids = _fair_ids(db, [ScheduledPost.status == "PREPARED", ScheduledPost.next_action == "HANDOFF",
                         ScheduledPost.next_action_at <= now],
                    ScheduledPost.next_action_at, batch=s.dispatch_sweep_batch, per_client=s.dispatch_sweep_per_client)
    for post in _lock_batch(db, ids):
        if post.status != "PREPARED" or post.next_action != "HANDOFF" or post.next_action_at is None:
            continue
        decided = _gate(db, post, "HANDOFF", res)
        if decided is None:
            continue
        _conn, now = decided
        action = _new_action(db, post, "HANDOFF", eligible_at=post.scheduled_at, now=now)
        if action is None:
            res.stale += 1
            continue
        db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id, ScheduledPost.generation == post.generation)
                   .values(next_action_at=None, dispatch_reason=None, updated_at=func.now()))
        core.audit(db, post, "dispatch.handoff_queued", from_status="PREPARED", to_status="PREPARED",
                   details={"action_id": str(action.id), "schedule_generation": post.generation})
        res.handoffs_queued += 1


def retry_pass(db: Session, res: SweepResult) -> None:
    """Actions waiting for a retry (or for a pause/temporary outage to clear) are re-armed when their
    durable ``next_attempt_at`` has passed. Nothing is ever parked in Redis with a long ETA."""
    s = get_settings()
    now = clock.db_time(db)
    ids = list(db.execute(
        select(DispatchAction.id).where(DispatchAction.status == "RETRY_WAIT", DispatchAction.next_attempt_at <= now)
        .order_by(DispatchAction.next_attempt_at, DispatchAction.id).limit(s.dispatch_sweep_batch)).scalars())
    for aid in ids:
        post, a = core.lock_post_then_action(db, aid)
        if post is None or a is None or a.status != "RETRY_WAIT" or a.next_attempt_at > clock.db_time(db):
            continue
        if post.status in core.QUARANTINED and a.step != "RECONCILE":
            continue  # never re-armed (only read-only reconciliation reads may be)
        if post.generation != a.schedule_generation or post.current_revision_no != a.revision_no:
            core.supersede_open_actions(db, post.id, post.client_id, "stale_generation",
                                        keep_generation=post.generation)
            res.stale += 1
            continue
        reason = core.pause_reason(db, post)
        now = clock.db_time(db)
        if reason:  # still paused: push the wake-up out, spend nothing
            db.execute(update(DispatchAction).where(DispatchAction.id == a.id).values(
                next_attempt_at=now + timedelta(seconds=max(1.0, s.dispatch_sweep_interval * 2)),
                last_error_code=reason, updated_at=func.now()))
            res.paused += 1
            continue
        db.execute(update(DispatchAction).where(DispatchAction.id == a.id, DispatchAction.status == "RETRY_WAIT")
                   .values(status="QUEUED", delivery_seq=DispatchAction.delivery_seq + 1,
                           deliveries=DispatchAction.deliveries + 1, next_attempt_at=None, updated_at=func.now()))
        a = db.execute(select(DispatchAction).where(DispatchAction.id == a.id)
                       .execution_options(populate_existing=True)).scalar_one()
        core.arm(db, a)
        if post.status == "RETRY_WAIT":
            core.move(db, post, "retry_resume", event="dispatch.retry", next_action="PREPARE", next_action_at=None,
                      details={"action_id": str(a.id), "attempts": a.attempts})
        res.retries_rearmed += 1


def sweep_once(db_factory) -> SweepResult:
    """One bounded sweep. Each pass commits on its own; any failure rolls back only that pass."""
    res = SweepResult()
    from .publisher import publish_pass
    for p in (missed_pass, prepare_pass, handoff_pass, retry_pass, publish_pass):
        with db_factory() as db:
            try:
                p(db, res)
                db.commit()
            except Exception:
                db.rollback()
                raise
        faults.hit("sweep.after_commit", **{"pass": p.__name__})
    return res
