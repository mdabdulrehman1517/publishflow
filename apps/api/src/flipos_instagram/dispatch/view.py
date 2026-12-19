"""Server-rendered dispatch view for one post (operator view, /schedule and the draft page).

The UI shows what this returns and nothing more: labels, tone, planned vs observed times, the reason
something is held, the last SAFE error code, and which buttons are allowed. A simulated handoff is
labelled "waiting for publisher (simulation)" with a neutral tone: there is no success tone at all,
because nothing in this phase publishes.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain.permissions import role_allows
from ..domain.states import EDITABLE_STATUSES, RESCHEDULABLE_STATUSES, PostStatus, find_transition
from ..models import DispatchAction, ScheduledPost
from ..schemas import DispatchViewOut
from ..settings import get_settings
from . import core

_LABELS: dict[str, tuple[str, str]] = {
    # status -> (label, tone)   tones: neutral | info | warn | error (never success)
    "DRAFT": ("Not scheduled", "neutral"),
    "AWAITING_APPROVAL": ("Awaiting approval: nothing will be prepared until approved", "info"),
    "PENDING": ("Scheduled: waiting for the local preparation window", "info"),
    "QUEUED": ("Queued for local preparation (simulation)", "info"),
    "PREPARING": ("Preparing locally (simulation)", "info"),
    "PREPARED": ("Prepared locally (simulation): waiting for the due time", "info"),
    "AWAITING_PUBLISHER": ("Handed off at due time: waiting for publisher (simulation, not published)", "neutral"),
    "RETRY_WAIT": ("Waiting to retry local preparation", "warn"),
    "BLOCKED_AUTH": ("Blocked: the Instagram account needs to be reconnected", "error"),
    "NEEDS_REVIEW": ("Needs operator review", "error"),
    "MISSED": ("Missed: not handed off within the grace period", "error"),
    "CANCELLED": ("Cancelled", "neutral"),
    "PUBLISHING": ("Quarantined: reconciliation required (read-only)", "error"),
    "UNKNOWN_PUBLISH": ("Quarantined: reconciliation required (read-only)", "error"),
    "READY": ("Ready (reserved for a real provider container; not used in this phase)", "warn"),
    "FAILED": ("Failed", "error"),
    "PUBLISHED": ("Published", "neutral"),
}

_PAUSE_LABEL = {"paused_global": "Paused: all dispatch is paused by an operator",
                "paused_client": "Paused: dispatch is paused for this client",
                "paused_account": "Paused: dispatch is paused for this Instagram account"}

_PAUSABLE = {"PENDING", "QUEUED", "PREPARED", "RETRY_WAIT"}


def build(db: Session, post: ScheduledPost, role: str) -> DispatchViewOut:
    s = get_settings()
    label, tone = _LABELS.get(post.status, (post.status, "neutral"))
    paused = core.pause_reason(db, post) if post.status in _PAUSABLE else None
    if paused:
        label, tone = _PAUSE_LABEL[paused], "warn"
    last = db.execute(select(DispatchAction.step, DispatchAction.status, DispatchAction.last_error_code,
                             DispatchAction.attempts, DispatchAction.deliveries, DispatchAction.next_attempt_at)
                      .where(DispatchAction.post_id == post.id, DispatchAction.client_id == post.client_id)
                      .order_by(DispatchAction.created_at.desc()).limit(1)).first()
    planned_prepare = core.prepare_at(post) if post.scheduled_at else None
    deadline = post.scheduled_at + timedelta(seconds=s.dispatch_late_grace_seconds) if post.scheduled_at else None
    status = PostStatus(post.status)
    actions = []
    if status in EDITABLE_STATUSES and role_allows(role, "post.update"):
        actions.append("edit")
    if status in RESCHEDULABLE_STATUSES and role_allows(role, "post.schedule"):
        actions.append("change_time")
    for a in ("unschedule", "cancel"):
        t = find_transition(status, a)
        if t is not None and t.actor == "user" and role_allows(role, t.permission or ""):
            actions.append(a)
    return DispatchViewOut(
        state=paused or post.status.lower(), label=label, tone=tone, simulated=True,
        prepare_at=planned_prepare, due_at=post.scheduled_at, deadline_at=deadline,
        prepared_at=post.prepared_at, handed_off_at=post.handed_off_at, missed_at=post.missed_at,
        next_action=post.next_action, next_action_at=post.next_action_at,
        reason=paused or post.dispatch_reason,
        last_step=last.step if last else None, last_step_status=last.status if last else None,
        last_error_code=last.last_error_code if last else None,
        attempts=last.attempts if last else 0, deliveries=last.deliveries if last else 0,
        retry_at=last.next_attempt_at if last and last.status == "RETRY_WAIT" else None,
        allowed=actions,
        dispatcher_enabled=s.dispatch_enabled,
    )
