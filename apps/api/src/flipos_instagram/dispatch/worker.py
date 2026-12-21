"""The dispatch consumer. A message carries ONLY opaque ids: {v, action_id, client_id, seq, message_id}.

Per message:
1. **claim** (one short transaction), canonical lock order: pause gate (shared advisory locks) -> post FOR
   UPDATE -> connection FOR SHARE -> action FOR UPDATE -> database time. Unknown, foreign, malformed, superseded, finished or
   out-of-sequence messages are recorded and ignored. Eligibility (the shared Phase 4 predicate, adapted
   per step) is re-checked. A current action gets ``status=CLAIMED``, ``fence = fence + 1`` and a lease.
2. **work** with NO lock and NO open transaction. PREPARE runs the local, clearly simulated preparation
   handler (checks the stored revision and its verified assets; bounded; heartbeats the lease).
   HANDOFF does nothing outside the database.
3. **complete** (one short transaction): the same locks, then ``WHERE status='CLAIMED' AND fence=<ours>``.
   Eligibility is checked AGAIN against database time (the handoff opens only at the due instant, and a
   pause committed before this point blocks it). A unique local completion record is inserted (a
   duplicate consumer hits the unique key and creates no second effect).

Fencing protects LOCAL state only: a stale worker cannot overwrite a newer attempt. It could not retract
an HTTP request a paused-then-resumed worker had already sent; that is why this phase sends nothing, and
why Prompt 6 needs a durable publish intent and reconciliation of ambiguous results.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..media import attach
from ..media import storage as st
from ..models import DispatchAction, DispatchDelivery, DispatchExecution, PostRevision, ScheduledPost
from ..scheduling import eligibility, validate
from ..services.audio import audio_problems  # at import time: a first job must not pay for it
from ..settings import get_settings
from . import clock, core, faults

log = logging.getLogger("flipos.dispatch.worker")


class Recoverable(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Permanent(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Claim:
    action_id: uuid.UUID
    client_id: uuid.UUID
    post_id: uuid.UUID
    revision_no: int
    generation: int
    step: str
    fence: int
    fmt: str | None
    work_key: str = ""


LOCAL_STEPS = ("PREPARE", "HANDOFF")
PROVIDER_STEPS = ("CREATE_CONTAINER", "POLL_CONTAINER", "PUBLISH", "RECONCILE")


def worker_id() -> str:
    return f"worker:{socket.gethostname()}:{os.getpid()}"[:80]


def _record(db: Session, payload: dict, outcome: str, worker: str, action: DispatchAction | None = None) -> None:
    def _uuid(v):
        try:
            return uuid.UUID(str(v))
        except (ValueError, TypeError):
            return None
    seq = payload.get("seq") if isinstance(payload.get("seq"), int) else None
    db.execute(pg_insert(DispatchDelivery).values(
        message_id=_uuid(payload.get("message_id")), action_id=action.id if action else _uuid(payload.get("action_id")),
        client_id=action.client_id if action else None, delivery_seq=seq, outcome=outcome[:48], worker=worker))


def _parse(payload) -> tuple[uuid.UUID, uuid.UUID, int] | None:
    if not isinstance(payload, dict) or payload.get("v") != 1:
        return None
    if set(payload) - {"v", "action_id", "client_id", "seq", "message_id"}:
        return None  # anything extra (captions, URLs, tokens...) is refused outright
    try:
        aid, cid = uuid.UUID(str(payload["action_id"])), uuid.UUID(str(payload["client_id"]))
        uuid.UUID(str(payload["message_id"]))
    except (KeyError, ValueError, TypeError):
        return None
    seq = payload.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        return None
    return aid, cid, seq


def _lock(db: Session, action_id: uuid.UUID, client_id: uuid.UUID):
    """Canonical order (see core): pause gate -> post -> connection -> action. The action is first read
    WITHOUT a lock only to learn its post; it is locked (and re-read) last."""
    core.lock_pause_gate(db, client_id)
    peek = db.execute(select(DispatchAction.post_id, DispatchAction.client_id)
                      .where(DispatchAction.id == action_id)).first()
    if peek is None:
        return None, None, None
    if peek.client_id != client_id:
        return "foreign", None, None
    post = db.execute(select(ScheduledPost).where(ScheduledPost.id == peek.post_id,
                                                  ScheduledPost.client_id == client_id)
                      .with_for_update().execution_options(populate_existing=True)).scalar_one()
    conn = core.destination(db, post)
    action = db.execute(select(DispatchAction).where(DispatchAction.id == action_id).with_for_update()
                        .execution_options(populate_existing=True)).scalar_one()
    return action, post, conn


def _close(db: Session, action: DispatchAction, status: str, code: str, **extra) -> None:
    db.execute(update(DispatchAction).where(DispatchAction.id == action.id).values(
        status=status, last_error_code=code[:48], lease_owner=None, lease_expires_at=None, updated_at=func.now(),
        **extra))


def _not_eligible(db: Session, action: DispatchAction, post: ScheduledPost, reason: str, now) -> str:
    """Apply the shared reaction to an ineligible action; returns the recorded outcome."""
    s = get_settings()
    if reason in eligibility.STALE_REASONS:
        _close(db, action, "SUPERSEDED", reason)
        return f"stale:{reason}"
    if reason == "missed_deadline":
        _close(db, action, "SUPERSEDED", reason)
        if core.move(db, post, "miss", event="dispatch.missed", dispatch_reason="missed_deadline", missed_at=now,
                     next_action=None, next_action_at=None, details={"step": action.step}):
            core.supersede_open_actions(db, post.id, post.client_id, "missed_deadline")
        return "missed"
    if reason in eligibility.WAIT_REASONS or reason.startswith("paused_"):
        # Not due yet, paused, or the destination is only temporarily unavailable: wait without spending an
        # attempt; the sweep re-arms it from the durable next_attempt_at.
        wait = core.backoff(1) if reason == "target_temporarily_unavailable" else timedelta(
            seconds=max(1.0, s.dispatch_sweep_interval))
        when = now + wait
        if reason == "not_due":  # never earlier than the gate itself (database time decides)
            when = max(when, core.gate_at(post, action.step))
        db.execute(update(DispatchAction).where(DispatchAction.id == action.id).values(
            status="RETRY_WAIT", next_attempt_at=when, last_error_code=reason[:48], lease_owner=None,
            lease_expires_at=None, updated_at=func.now()))
        if post.dispatch_reason != reason and reason != "not_due":
            db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id).values(dispatch_reason=reason[:48]))
        return f"wait:{reason}"
    if reason in eligibility.BLOCK_REASONS:
        _close(db, action, "FAILED", reason)
        if core.move(db, post, "prepare_blocked_auth", event="dispatch.blocked", dispatch_reason=reason[:48],
                     next_action=None, next_action_at=None, details={"reason": reason, "step": action.step}):
            core.supersede_open_actions(db, post.id, post.client_id, "blocked")
        return f"blocked:{reason}"
    _close(db, action, "FAILED", reason)
    if post.status == "PREPARING":
        core.move(db, post, "prepare_needs_review", event="dispatch.needs_review", dispatch_reason=reason[:48],
                  next_action=None, next_action_at=None, details={"reason": reason})
    elif action.step in PROVIDER_STEPS and post.status in ("PREPARED", "AWAITING_PUBLISHER"):
        if core.move(db, post, "provider_needs_review", event="dispatch.needs_review", dispatch_reason=reason[:48],
                     publish_reason=reason[:48], publish_next_at=None, next_action=None, next_action_at=None,
                     details={"reason": reason, "step": action.step}):
            core.supersede_open_actions(db, post.id, post.client_id, reason)
    else:
        db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id).values(dispatch_reason=reason[:48]))
    return f"review:{reason}"


def claim(db: Session, payload: dict, worker: str) -> Claim | None:
    parsed = _parse(payload)
    if parsed is None:
        _record(db, payload if isinstance(payload, dict) else {}, "malformed", worker)
        db.commit()
        return None
    action_id, client_id, seq = parsed
    problem = get_settings().dispatch_config_problem()
    if problem:
        _record(db, payload, f"idle:{problem}", worker)
        db.commit()
        return None
    action, post, conn = _lock(db, action_id, client_id)
    if action is None:
        _record(db, payload, "unknown_action", worker)
        db.commit()
        return None
    if action == "foreign":  # the action exists but belongs to another client: forged or mixed-up message
        _record(db, {k: v for k, v in payload.items() if k != "action_id"}, "foreign_client", worker)
        db.commit()
        return None
    now = clock.db_time(db)
    if action.step not in LOCAL_STEPS + PROVIDER_STEPS:
        # Fail closed: an unknown step is never treated as anything else (no handoff, no effect).
        if action.status in ("QUEUED", "CLAIMED", "RETRY_WAIT"):
            _close(db, action, "FAILED", "unsupported_step")
        _record(db, payload, "unsupported_step", worker, action)
        db.commit()
        return None
    reconcile = action.step == "RECONCILE"
    if post.status in core.QUARANTINED and not reconcile:
        outcome = "quarantined"            # read-only: recorded, nothing changed
    elif reconcile and post.status not in ("UNKNOWN_PUBLISH", "PUBLISHED_ID_PENDING") and action.status in (
            "QUEUED", "CLAIMED", "RETRY_WAIT"):
        _close(db, action, "SUPERSEDED", "not_held")
        outcome = "stale:not_held"
    elif action.status == "SUCCEEDED":
        outcome = "already_completed"
    elif action.status in ("SUPERSEDED", "FAILED", "EXHAUSTED"):
        outcome = f"closed:{action.status.lower()}"
    elif seq != action.delivery_seq:
        outcome = "stale_sequence"
    elif action.status == "RETRY_WAIT":
        outcome = "retry_wait"
    elif action.status == "CLAIMED" and action.lease_expires_at and action.lease_expires_at > now:
        outcome = "lease_held"
    else:
        outcome = None
    if outcome:
        _record(db, payload, outcome, worker, action)
        db.commit()
        return None
    reason = core.pause_reason(db, post)
    now = clock.db_time(db)  # after every lock
    s = get_settings()
    problem = s.publish_config_problem() if action.step in PROVIDER_STEPS else None
    if problem or (reconcile and reason):
        # Provider work while simulated publishing is off (or paused, for reads): wait, spend nothing.
        db.execute(update(DispatchAction).where(DispatchAction.id == action.id).values(
            status="RETRY_WAIT", next_attempt_at=now + timedelta(seconds=max(5, s.publish_quota_defer_seconds)),
            last_error_code=(problem or reason)[:48], lease_owner=None, lease_expires_at=None, updated_at=func.now()))
        _record(db, payload, f"wait:{problem or reason}", worker, action)
        db.commit()
        return None
    got = (eligibility.Eligibility(True) if reconcile else
           core.check(db, post, conn, core.task_of(action), step=action.step, phase="claim", now=now))
    if reason and got.eligible:
        got = eligibility.Eligibility(False, reason)
    if not got.eligible:
        outcome = _not_eligible(db, action, post, got.reason or "unknown", now)
        _record(db, payload, outcome, worker, action)
        db.commit()
        return None
    if action.attempts >= s.dispatch_max_attempts:
        _close(db, action, "EXHAUSTED", "attempts_exhausted")
        if action.step in PROVIDER_STEPS and post.status in ("PREPARED", "AWAITING_PUBLISHER"):
            if core.move(db, post, "provider_needs_review", event="dispatch.needs_review",
                         dispatch_reason="attempts_exhausted", publish_reason="attempts_exhausted",
                         publish_next_at=None, next_action=None, next_action_at=None,
                         details={"attempts": action.attempts, "step": action.step}):
                core.supersede_open_actions(db, post.id, post.client_id, "attempts_exhausted")
        elif post.status in ("QUEUED", "PREPARING"):
            core.move(db, post, "prepare_needs_review" if post.status == "PREPARING" else "delivery_needs_review",
                      event="dispatch.needs_review", dispatch_reason="attempts_exhausted", next_action=None,
                      next_action_at=None, details={"attempts": action.attempts})
        _record(db, payload, "exhausted", worker, action)
        db.commit()
        return None
    fence = action.fence + 1
    db.execute(update(DispatchAction).where(DispatchAction.id == action.id).values(
        status="CLAIMED", fence=fence, lease_owner=worker, lease_expires_at=now + timedelta(seconds=s.dispatch_lease_seconds),
        attempts=DispatchAction.attempts + 1, first_claimed_at=func.coalesce(DispatchAction.first_claimed_at, now),
        updated_at=func.now()))
    if action.step == "PREPARE" and post.status == "QUEUED":
        core.move(db, post, "start_preparing", event="dispatch.claimed", details={"action_id": str(action.id),
                                                                                    "fence": fence})
    _record(db, payload, "claimed", worker, action)
    db.commit()
    return Claim(action.id, action.client_id, action.post_id, action.revision_no, action.schedule_generation,
                 action.step, fence, post.format, action.work_key or "")


def heartbeat(db_factory, c: Claim, worker: str) -> bool:
    """Extend OUR lease (only while the fence is still ours)."""
    s = get_settings()
    with db_factory() as db:
        now = clock.db_time(db)
        ok = db.execute(update(DispatchAction).where(
            DispatchAction.id == c.action_id, DispatchAction.status == "CLAIMED", DispatchAction.fence == c.fence)
            .values(lease_expires_at=now + timedelta(seconds=s.dispatch_lease_seconds), updated_at=func.now()))
        db.commit()
        return bool(ok.rowcount)


def prepare(db_factory, c: Claim, worker: str) -> dict:
    """LOCAL preparation: the exact stored revision, its ordered verified assets and their
    stored bytes. No provider call, no container, no media URL handed to anything."""
    s = get_settings()
    with db_factory() as db:
        rev = db.execute(select(PostRevision).where(PostRevision.post_id == c.post_id,
                                                    PostRevision.client_id == c.client_id,
                                                    PostRevision.revision_no == c.revision_no)).scalar_one()
        items = attach.items_for_revision(db, c.client_id, rev.id)
        assets = [a for _, a in items]
        post = db.execute(select(ScheduledPost).where(ScheduledPost.id == c.post_id,
                                                      ScheduledPost.client_id == c.client_id)).scalar_one()
        problems = validate.errors(audio_problems(
            db, client_id=c.client_id, post_id=c.post_id, audio=rev.audio, fmt=rev.format,
            asset_ids=[a.id for a in assets], conn=core.destination(db, post, share=False))
            + validate.media_problems(rev.format, assets))
        keys = [(a.storage_key, a.byte_size, a.kind) for a in assets]
        fmt = rev.format
        db.rollback()
    if problems:
        raise Permanent(problems[0].code)
    faults.hit("worker.prepare", post_id=c.post_id, step=c.step, action_id=c.action_id)
    storage = st.get_storage()
    checked = 0
    last_beat = time.monotonic()
    for key, size, kind in keys:
        try:
            got = storage.stat(key)
        except st.StorageError as e:
            raise Recoverable("storage_unavailable") from e
        if got is None:
            raise Permanent("asset_bytes_missing")
        if got != size:
            raise Permanent("asset_bytes_changed")
        if kind == "VIDEO" and s.publish_target == "simulated" and s.dispatch_sim_prepare_ms_per_video:
            time.sleep(s.dispatch_sim_prepare_ms_per_video / 1000)  # bounded simulated work
        checked += 1
        if time.monotonic() - last_beat > s.dispatch_lease_seconds / 3:
            if not heartbeat(db_factory, c, worker):
                raise Recoverable("lease_lost")
            last_beat = time.monotonic()
    return {"simulated": s.publish_target == "simulated", "format": fmt, "asset_count": checked,
            "total_bytes": sum(size for _, size, _ in keys)}


def complete(db_factory, c: Claim, worker: str, details: dict) -> str:
    with db_factory() as db:
        action, post, conn = _lock(db, c.action_id, c.client_id)
        if not isinstance(action, DispatchAction) or action.status != "CLAIMED" or action.fence != c.fence:
            db.rollback()
            return "fenced_out"  # a newer claim (or a supersede) owns this action now: write nothing
        if post.status in core.QUARANTINED:
            db.rollback()
            return "quarantined"
        now = clock.db_time(db)
        reason = core.pause_reason(db, post) if c.step == "HANDOFF" else None
        got = core.check(db, post, conn, core.task_of(action), step=c.step, phase="complete", now=now)
        if reason and got.eligible:
            got = eligibility.Eligibility(False, reason)
        if not got.eligible:
            outcome = _not_eligible(db, action, post, got.reason or "unknown", now)
            db.commit()
            return outcome
        ins = db.execute(pg_insert(DispatchExecution).values(
            client_id=c.client_id, post_id=c.post_id, revision_no=c.revision_no, schedule_generation=c.generation,
            step=c.step, action_id=c.action_id, fence=c.fence, mode=get_settings().publish_target, observed_at=now,
            details={**details, "planned_utc": post.scheduled_at.isoformat(),
                     "lag_seconds": round((now - (core.prepare_at(post) if c.step == "PREPARE"
                                                  else post.scheduled_at)).total_seconds(), 3)},
        ).on_conflict_do_nothing(constraint="uq_dispatch_executions_once").returning(DispatchExecution.id)
        ).scalar_one_or_none()
        db.execute(update(DispatchAction).where(DispatchAction.id == c.action_id, DispatchAction.fence == c.fence)
                   .values(status="SUCCEEDED", completed_at=now, lease_owner=None, lease_expires_at=None,
                           last_error_code=None if ins else "duplicate_effect_prevented", updated_at=func.now()))
        if ins is None:
            db.commit()
            return "duplicate_effect_prevented"
        from . import publisher
        sim = get_settings().publish_target == "simulated"
        suffix = "_simulated" if sim else ""
        if c.step == "PREPARE":
            core.move(db, post, "prepared_locally", event=f"dispatch.prepared{suffix}", prepared_at=now,
                      next_action="HANDOFF", next_action_at=post.scheduled_at, dispatch_reason=None,
                      **publisher.authorize_on_prepared(post, now),
                      details={"simulated": sim, "asset_count": details.get("asset_count")})
        else:
            core.move(db, post, "handoff", event=f"dispatch.handed_off{suffix}", handed_off_at=now,
                      next_action=None, next_action_at=None, dispatch_reason=None, **publisher.on_handoff(post, now),
                      details={"simulated": sim, "published": False})
        db.commit()
        return "completed"


def fail(db_factory, c: Claim, code: str, *, permanent: bool) -> str:
    s = get_settings()
    with db_factory() as db:
        action, post, _conn = _lock(db, c.action_id, c.client_id)
        if not isinstance(action, DispatchAction) or action.status != "CLAIMED" or action.fence != c.fence:
            db.rollback()
            return "fenced_out"
        if post.status in core.QUARANTINED and c.step != "RECONCILE":
            db.rollback()
            return "quarantined"     # never re-driven; the watchdog decides what an expired send claim means
        now = clock.db_time(db)
        if permanent or action.attempts >= s.dispatch_max_attempts:
            final = "FAILED" if permanent else "EXHAUSTED"
            _close(db, action, final, code)
            if post.status == "PREPARING":
                core.move(db, post, "prepare_needs_review", event="dispatch.needs_review", dispatch_reason=code[:48],
                          next_action=None, next_action_at=None, details={"code": code, "attempts": action.attempts})
            elif c.step in PROVIDER_STEPS and post.status in ("PREPARED", "AWAITING_PUBLISHER") and core.move(
                    db, post, "provider_needs_review", event="dispatch.needs_review", dispatch_reason=code[:48],
                    publish_reason=code[:48], publish_next_at=None, next_action=None, next_action_at=None,
                    details={"code": code, "attempts": action.attempts, "step": c.step}):
                core.supersede_open_actions(db, post.id, post.client_id, code)
            db.commit()
            return f"{final.lower()}:{code}"
        when = now + core.backoff(action.attempts)
        db.execute(update(DispatchAction).where(DispatchAction.id == c.action_id, DispatchAction.fence == c.fence)
                   .values(status="RETRY_WAIT", next_attempt_at=when, last_error_code=code[:48], lease_owner=None,
                           lease_expires_at=None, updated_at=func.now()))
        if post.status == "PREPARING":
            core.move(db, post, "prepare_retry", event="dispatch.retry_scheduled", resume_step="PREPARE",
                      next_action="PREPARE", next_action_at=when, dispatch_reason=code[:48],
                      details={"code": code, "attempts": action.attempts})
        elif c.step in PROVIDER_STEPS:
            db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id)
                       .values(publish_reason=code[:48], updated_at=func.now()))
        db.commit()
        return f"retry:{code}"


_counters = {"received": 0, "completed": 0}
_counters_lock = threading.Lock()


def handle(db_factory, payload: dict, worker: str | None = None) -> str:
    """Entry point for one received message. Never raises for business outcomes."""
    worker = worker or worker_id()
    with _counters_lock:
        _counters["received"] += 1
    with db_factory() as db:
        c = claim(db, payload, worker)
    if c is None:
        return "ignored"
    faults.hit("worker.after_claim", post_id=c.post_id, step=c.step, action_id=c.action_id)
    if c.step in PROVIDER_STEPS:
        from . import publisher
        out = publisher.run(db_factory, c, worker)
        log.info("dispatch action=%s step=%s fence=%s outcome=%s", c.action_id, c.step, c.fence, out)
        return out
    if c.step not in LOCAL_STEPS:   # unreachable (claim refuses it); fail closed, never a handoff
        return fail(db_factory, c, "unsupported_step", permanent=True)
    try:
        details = prepare(db_factory, c, worker) if c.step == "PREPARE" else {
            "simulated": get_settings().publish_target == "simulated"}
    except (Recoverable, faults.InjectedRecoverable) as e:
        return fail(db_factory, c, getattr(e, "code", "recoverable"), permanent=False)
    except (Permanent, faults.InjectedPermanent) as e:
        return fail(db_factory, c, getattr(e, "code", "permanent"), permanent=True)
    faults.hit("worker.before_complete", post_id=c.post_id, step=c.step, action_id=c.action_id)
    out = complete(db_factory, c, worker, details)
    if out == "completed":
        with _counters_lock:
            _counters["completed"] += 1
    log.info("dispatch action=%s step=%s fence=%s outcome=%s", c.action_id, c.step, c.fence, out)
    return out
