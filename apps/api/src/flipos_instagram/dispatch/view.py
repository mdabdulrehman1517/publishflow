"""Server-rendered dispatch view for one post (operator view, /schedule and the draft page).

The UI shows what this returns and nothing more: labels, tone, planned vs observed times, the reason
something is held, the last SAFE error code, and which buttons are allowed. A simulated handoff is
labelled "waiting for publisher (simulation)" with a neutral tone.

Prompt 6: a post authorized for simulated publishing shows its publish stage, its containers, its one
intent and the reconcile budget. The only success tone is for a SIMULATED publication, and its label says
so in words ("Published in simulation: no real Instagram post"). A post scheduled to a live account uses the
separate live labels; "Published on Instagram" appears only after Instagram returned the media id.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain.permissions import role_allows
from ..domain.states import EDITABLE_STATUSES, RESCHEDULABLE_STATUSES, PostStatus, find_transition
from ..models import DispatchAction, PublishContainer, PublishEvidence, PublishIntent, ScheduledPost
from ..schemas import DispatchViewOut, PublishContainerOut, PublishIntentOut
from ..settings import get_settings
from . import core

_LABELS: dict[str, tuple[str, str]] = {
    # status -> (label, tone)   tones: neutral | info | warn | error | success (success ONLY for a simulated publication)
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
    "PUBLISHING": ("Quarantined: the final publish request is in flight (simulation). Nothing can be changed",
                   "warn"),
    "UNKNOWN_PUBLISH": ("Quarantined: publish outcome unknown (simulation). Held: read-only reconciliation only",
                        "error"),
    "PUBLISHED_ID_PENDING": ("Confirmed published in simulation · ID unavailable (no real Instagram post)",
                             "success"),
    "READY": ("Ready (reserved for a real provider container; not used in this phase)", "warn"),
    "FAILED": ("Failed", "error"),
    "PUBLISHED": ("Published", "neutral"),
}

_LIVE_LABELS: dict[str, tuple[str, str]] = {
    # The same states for a post scheduled to a LIVE Instagram account (never mixes the word "simulation" in).
    "PENDING": ("Scheduled: waiting for the preparation window", "info"),
    "QUEUED": ("Queued for preparation", "info"),
    "PREPARING": ("Preparing", "info"),
    "PREPARED": ("Prepared: waiting for the due time", "info"),
    "AWAITING_PUBLISHER": ("Due: publishing to Instagram", "info"),
    "RETRY_WAIT": ("Waiting to retry preparation", "warn"),
    "PUBLISHING": ("The publish request is in flight. Nothing can be changed", "warn"),
    "UNKNOWN_PUBLISH": ("Outcome unknown: Instagram may or may not have published this. It is never sent again; only "
                        "read-only checks run. Look at the Instagram account", "error"),
    "PUBLISHED_ID_PENDING": ("Published on Instagram, but the post's id could not be read. Check the account", "warn"),
    "PUBLISHED": ("Published on Instagram", "success"),
}
_LIVE_STAGE = {
    ("PREPARED", "creating_containers"): "Prepared: sending the media to Instagram (not published yet)",
    ("PREPARED", "rebuilding_container"): "Prepared: sending the media to Instagram again (not published yet)",
    ("PREPARED", "processing"): "Prepared: Instagram is processing the media (not published yet)",
    ("PREPARED", "ready_waiting_for_due"): "Ready: waiting for the due time",
    ("AWAITING_PUBLISHER", "quota_deferred"): "Due: waiting for Instagram's publishing limit",
}

_PAUSE_LABEL = {"paused_global": "Paused: all dispatch is paused by an operator",
                "paused_client": "Paused: dispatch is paused for this client",
                "paused_account": "Paused: dispatch is paused for this Instagram account"}

_PAUSABLE = {"PENDING", "QUEUED", "PREPARED", "RETRY_WAIT", "AWAITING_PUBLISHER"}

_STAGE_LABEL = {
    # (status, stage) -> label for posts authorized for SIMULATED publishing
    ("PREPARED", "creating_containers"): "Prepared: creating containers in the simulator (not Instagram)",
    ("PREPARED", "rebuilding_container"): "Prepared: rebuilding a container in the simulator (not Instagram)",
    ("PREPARED", "processing"): "Prepared: the simulator is processing the media (not Instagram)",
    ("PREPARED", "ready_waiting_for_due"): "Ready in the simulator: waiting for the due time",
    ("AWAITING_PUBLISHER", "quota_deferred"): "Due: waiting for publishing quota (simulation)",
}


def _publish_label(post: ScheduledPost) -> tuple[str, str] | None:
    if post.target_environment == "live":
        if post.status == "UNKNOWN_PUBLISH" and post.publish_stage in ("withheld_unsent", "abandoned_unsent"):
            return "Held: the publish request was never sent. Not published; duplicate the post to try again", "error"
        lbl = _LIVE_STAGE.get((post.status, post.publish_stage or ""))
        return (lbl, "info") if lbl else _LIVE_LABELS.get(post.status)
    if post.publish_mode != "simulated":
        return None
    if post.status == "PUBLISHED":
        return "Published in simulation: no real Instagram post", "success"
    if post.status == "AWAITING_PUBLISHER":
        return _STAGE_LABEL.get((post.status, post.publish_stage or ""),
                                ("Due: publishing to the simulator (not Instagram)")), "info"
    if post.status == "PREPARED":
        lbl = _STAGE_LABEL.get((post.status, post.publish_stage or ""))
        return (lbl, "info") if lbl else None
    if post.status == "UNKNOWN_PUBLISH" and post.publish_stage in ("withheld_unsent", "abandoned_unsent"):
        return ("Held: the publish request was never sent (simulation). Not published; duplicate the post to "
                "try again", "error")
    return None


def build(db: Session, post: ScheduledPost, role: str) -> DispatchViewOut:
    s = get_settings()
    label, tone = _LABELS.get(post.status, (post.status, "neutral"))
    paused = core.pause_reason(db, post) if post.status in _PAUSABLE else None
    if paused:
        label, tone = _PAUSE_LABEL[paused], "warn"
    elif (pl := _publish_label(post)) is not None:
        label, tone = pl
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
        state=paused or post.status.lower(), label=label, tone=tone, simulated=post.target_environment != "live",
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
        **_publish_view(db, post, role),
    )


def _publish_view(db: Session, post: ScheduledPost, role: str) -> dict:
    if post.publish_mode is None and post.publish_barrier_at is None:
        return {}
    conts = db.execute(select(PublishContainer).where(
        PublishContainer.post_id == post.id, PublishContainer.client_id == post.client_id,
        PublishContainer.schedule_generation == post.generation)
        .order_by(PublishContainer.ordinal, PublishContainer.build)).scalars().all()
    intent = db.execute(select(PublishIntent).where(PublishIntent.post_id == post.id,
                                                    PublishIntent.client_id == post.client_id)).scalar_one_or_none()
    permalink = db.execute(select(PublishEvidence.details["permalink"].astext).where(
        PublishEvidence.post_id == post.id, PublishEvidence.client_id == post.client_id,
        PublishEvidence.outcome == "permalink").order_by(PublishEvidence.id.desc()).limit(1)
    ).scalar_one_or_none() if post.publish_mode == "live" and post.provider_media_id else None
    return {
        "permalink": permalink, "publish_mode": post.publish_mode, "publish_stage": post.publish_stage, "publish_reason": post.publish_reason,
        "containers": [PublishContainerOut(ordinal=c.ordinal, build=c.build, kind=c.wire_kind, status=c.status,
                                           polls=c.polls) for c in conts],
        "intent": PublishIntentOut(status=intent.status, committed_at=intent.committed_at,
                                   send_started_at=intent.send_started_at, resolved_at=intent.resolved_at,
                                   outcome_code=intent.outcome_code) if intent else None,
        "provider_media_id": post.provider_media_id, "published_at": post.published_at,
        "publish_confirmed_at": post.publish_confirmed_at, "reconcile_reads": post.reconcile_reads,
        "reconcile_budget": post.reconcile_budget,
        "can_reconcile": post.status in ("UNKNOWN_PUBLISH", "PUBLISHED_ID_PENDING")
        and role_allows(role, "post.reconcile"),
    }
