"""Bounded recovery scan. Every pass is a small, indexed, ``SKIP LOCKED`` batch; nothing here sends.

1. Outbox rows LEASED past their lease (relay died before/after sending) -> PENDING (sent again later;
   duplicates are harmless).
2. Actions QUEUED whose CURRENT message was SENT more than ``DISPATCH_DELIVERY_DEADLINE_SECONDS`` ago and
   never claimed (Redis lost it, or it went to a dead worker) -> re-armed with a NEW delivery sequence
   and a new outbox row at a jittered, bounded ``next_attempt_at``; the old message becomes harmless
   (``stale_sequence``). After ``DISPATCH_MAX_DELIVERIES`` -> EXHAUSTED, post -> NEEDS_REVIEW.
3. Actions CLAIMED past their lease (worker died, or is paused) -> back to QUEUED with a new delivery
   sequence (the next claim gets a new fence, so the old worker is fenced out). Attempts are bounded.
4. Open actions whose post moved to another revision/generation -> SUPERSEDED.
5. Quarantine report: PUBLISHING / UNKNOWN_PUBLISH / PUBLISHED_ID_PENDING posts are counted for
   reconciliation and NEVER re-driven, resumed or turned into a new action, whatever their age or lease.
Prompt 6: an expired claim on a PUBLISH action whose post already holds an intent is NEVER re-armed: a
COMMITTED intent becomes ABANDONED (provably unsent), a SENDING one UNCERTAIN (see publisher.sender_lost).
Read-only RECONCILE actions are the only work re-armed on a held post.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import and_, exists, func, select, update
from sqlalchemy.orm import Session

from ..domain.states import QUARANTINED_STATUSES
from ..models import DispatchAction, DispatchOutbox, ScheduledPost
from ..settings import get_settings
from . import clock, core

log = logging.getLogger("flipos.dispatch.watchdog")


@dataclass
class WatchdogResult:
    relay_leases_released: int = 0
    lost_rearmed: int = 0
    claims_recovered: int = 0
    exhausted: int = 0
    superseded: int = 0
    senders_lost: int = 0
    reconciliation_required: int = 0
    quarantined: list = field(default_factory=list)

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if v and k != "quarantined"}
        return d


def _exhaust(db: Session, post: ScheduledPost, a: DispatchAction, code: str, res: WatchdogResult) -> None:
    """Caller holds post -> action locks (canonical order)."""
    db.execute(update(DispatchAction).where(DispatchAction.id == a.id).values(
        status="EXHAUSTED", last_error_code=code, lease_owner=None, lease_expires_at=None, updated_at=func.now()))
    if post.generation == a.schedule_generation:
        action = {"QUEUED": "delivery_needs_review", "PREPARED": "delivery_needs_review",
                  "PREPARING": "prepare_needs_review",
                  "AWAITING_PUBLISHER": "provider_needs_review" if a.step in core_provider_steps() else None,
                  }.get(post.status)
        if action:
            core.move(db, post, action, event="dispatch.needs_review", dispatch_reason=code, next_action=None,
                      next_action_at=None, details={"action_id": str(a.id), "deliveries": a.deliveries,
                                                    "attempts": a.attempts})
    res.exhausted += 1


def core_provider_steps() -> tuple[str, ...]:
    return ("CREATE_CONTAINER", "POLL_CONTAINER", "PUBLISH", "RECONCILE")


def _rearm(db: Session, a: DispatchAction, now, code: str) -> None:
    db.execute(update(DispatchAction).where(DispatchAction.id == a.id).values(
        status="QUEUED", delivery_seq=DispatchAction.delivery_seq + 1, deliveries=DispatchAction.deliveries + 1,
        lease_owner=None, lease_expires_at=None, last_error_code=code, updated_at=func.now()))
    a = db.execute(select(DispatchAction).where(DispatchAction.id == a.id)
                   .execution_options(populate_existing=True)).scalar_one()
    core.arm(db, a, at=now + core.backoff(a.deliveries))


def release_relay_leases(db: Session, res: WatchdogResult) -> None:
    now = clock.db_time(db)
    r = db.execute(update(DispatchOutbox).where(DispatchOutbox.status == "LEASED", DispatchOutbox.lease_expires_at < now)
                   .values(status="PENDING", lease_owner=None, lease_token=None, lease_expires_at=None,
                           last_error_code="relay_lease_expired"))
    res.relay_leases_released += r.rowcount or 0


def _lost_condition(cutoff):
    return exists().where(DispatchOutbox.action_id == DispatchAction.id,
                          DispatchOutbox.delivery_seq == DispatchAction.delivery_seq,
                          DispatchOutbox.status == "SENT", DispatchOutbox.sent_at < cutoff)


def recover_lost(db: Session, res: WatchdogResult) -> None:
    s = get_settings()
    now = clock.db_time(db)
    cutoff = now - timedelta(seconds=s.dispatch_delivery_deadline_seconds)
    ids = list(db.execute(select(DispatchAction.id).where(DispatchAction.status == "QUEUED", _lost_condition(cutoff))
                          .order_by(DispatchAction.updated_at).limit(s.dispatch_sweep_batch)).scalars())
    for aid in ids:
        post, a = core.lock_post_then_action(db, aid)
        if post is None or a is None or a.status != "QUEUED":
            continue
        if post.status in core.QUARANTINED and a.step != "RECONCILE":
            continue
        # Re-check under the lock: a claim or a fresh delivery may have happened since the unlocked scan.
        still_lost = db.execute(select(DispatchAction.id).where(
            DispatchAction.id == a.id, _lost_condition(clock.db_time(db) - timedelta(
                seconds=s.dispatch_delivery_deadline_seconds)))).first()
        if still_lost is None:
            continue
        if a.deliveries >= s.dispatch_max_deliveries:
            _exhaust(db, post, a, "delivery_exhausted", res)
        else:
            _rearm(db, a, clock.db_time(db), "message_lost")
            res.lost_rearmed += 1


def recover_claims(db: Session, res: WatchdogResult) -> None:
    s = get_settings()
    now = clock.db_time(db)
    ids = list(db.execute(select(DispatchAction.id).where(DispatchAction.status == "CLAIMED",
                                                          DispatchAction.lease_expires_at < now)
                          .order_by(DispatchAction.lease_expires_at).limit(s.dispatch_sweep_batch)).scalars())
    for aid in ids:
        post, a = core.lock_post_then_action(db, aid)
        if post is None or a is None or a.status != "CLAIMED" or a.lease_expires_at >= clock.db_time(db):
            continue          # completed, renewed or taken by someone else since the scan
        if a.step == "PUBLISH" and post.status in core.QUARANTINED:
            from .publisher import sender_lost
            sender_lost(db, post, a)            # never re-armed: ABANDONED (unsent) or UNCERTAIN (maybe sent)
            res.senders_lost += 1
            continue
        if post.status in core.QUARANTINED and a.step != "RECONCILE":
            continue          # never re-driven, whatever the lease says (reported by quarantine_report)
        if a.attempts >= s.dispatch_max_attempts or a.deliveries >= s.dispatch_max_deliveries:
            _exhaust(db, post, a, "attempts_exhausted", res)
            continue
        _rearm(db, a, clock.db_time(db), "lease_expired")
        if a.step == "PREPARE" and post.status == "PREPARING" and post.generation == a.schedule_generation:
            core.move(db, post, "requeue_lost_claim", event="dispatch.claim_recovered",
                      details={"action_id": str(a.id), "attempts": a.attempts})
        res.claims_recovered += 1


def supersede_stale(db: Session, res: WatchdogResult) -> None:
    s = get_settings()
    stale = (select(DispatchAction.id).join(ScheduledPost, and_(ScheduledPost.id == DispatchAction.post_id,
                                                                ScheduledPost.client_id == DispatchAction.client_id))
             .where(DispatchAction.status.in_(("QUEUED", "RETRY_WAIT")),
                    ScheduledPost.status.not_in(tuple(core.QUARANTINED)),
                    (ScheduledPost.generation != DispatchAction.schedule_generation)
                    | (ScheduledPost.current_revision_no != DispatchAction.revision_no))
             .limit(s.dispatch_sweep_batch))
    stale = stale.with_for_update(of=DispatchAction, skip_locked=True)
    r = db.execute(update(DispatchAction).where(DispatchAction.id.in_(stale))
                   .values(status="SUPERSEDED", last_error_code="stale_generation", updated_at=func.now()))
    res.superseded += r.rowcount or 0


def quarantine_report(db: Session, res: WatchdogResult) -> None:
    rows = db.execute(select(ScheduledPost.id, ScheduledPost.client_id, ScheduledPost.status,
                             ScheduledPost.provider_container_id.is_not(None))
                      .where(ScheduledPost.status.in_([x.value for x in QUARANTINED_STATUSES]))
                      .order_by(ScheduledPost.id).limit(200)).all()
    res.reconciliation_required = len(rows)
    res.quarantined = [{"post_id": str(r[0]), "status": r[2], "has_intent_reference": bool(r[3])} for r in rows]


def recover_once(db_factory) -> WatchdogResult:
    res = WatchdogResult()
    for p in (release_relay_leases, recover_lost, recover_claims, supersede_stale, quarantine_report):
        with db_factory() as db:
            try:
                p(db, res)
                db.commit()
            except Exception:
                db.rollback()
                raise
    return res
