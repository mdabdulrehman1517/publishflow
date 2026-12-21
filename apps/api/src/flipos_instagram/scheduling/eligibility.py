"""Dispatch eligibility: the one predicate every dispatch step calls before acting on a post.

Prompt 4 introduced it; Prompt 5's sweep, worker claim and worker completion all call it (through
``dispatch.core.check``) after their locks are held and with database time. It answers "may this exact
task act on this post right now?" A task carries the revision, schedule generation and connection
generation it was created for; any edit, reorder, reschedule, cancellation, approval reset, disconnect or
reconnect changes one of those, so a task made for an earlier state can never qualify.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..models import InstagramConnection, ScheduledPost


@dataclass(frozen=True)
class DispatchTask:
    post_id: object
    revision_no: int
    schedule_generation: int
    connection_generation: int


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    reason: str | None = None


def task_for(post: ScheduledPost) -> DispatchTask:
    """The task a Phase 5 scheduler would create for the post's CURRENT state."""
    return DispatchTask(post.id, post.current_revision_no, post.generation, post.target_connection_generation or 0)


def evaluate(post: ScheduledPost, conn: InstagramConnection | None, task: DispatchTask, *, now: datetime,
             requires_approval: bool, live_publishing_enabled: bool = False,
             statuses: tuple[str, ...] = ("PENDING",), gate_at: datetime | None = None,
             deadline: datetime | None = None, provider_mode: str | None = None) -> Eligibility:
    """Prompt 4 defaults: a PENDING post whose scheduled instant has arrived.

    Prompt 5 adapts the SAME predicate (never a copy) for each dispatch step:
    ``statuses``: the post statuses the step may act on (e.g. QUEUED/PREPARING for preparation,
    PREPARED for the handoff); ``gate_at``: the earliest instant the step may act (prepare_at for
    preparation, the due instant for the handoff; default the scheduled instant); ``deadline``: after
    this instant unsent work is MISSED; ``provider_mode``: the process's configured provider mode, which
    the destination's environment must match (a simulated identity never runs anywhere else)."""
    def no(reason: str) -> Eligibility:
        return Eligibility(False, reason)

    if task.post_id != post.id:
        return no("wrong_post")
    if post.status not in statuses:
        return no("not_pending")
    if task.schedule_generation != post.generation:
        return no("stale_generation")
    if not (task.revision_no == post.current_revision_no == post.scheduled_revision_no):
        return no("stale_revision")
    if requires_approval and not (post.approved_revision_no == post.current_revision_no
                                  and post.approved_generation == post.generation):
        return no("approval_missing")
    if post.scheduled_at is None or post.target_connection_id is None or post.target_account_id is None:
        return no("schedule_incomplete")
    if conn is None or conn.id != post.target_connection_id or conn.client_id != post.client_id:
        return no("target_missing")
    if conn.environment != post.target_environment or conn.provider_account_id != post.target_account_id:
        return no("target_changed")
    if conn.environment not in ("simulated", "live"):
        return no("target_not_schedulable")  # placeholders (local-seed) never qualify
    if (conn.environment == "simulated") != conn.provider_account_id.startswith("sim:"):
        return no("target_not_schedulable")  # a simulated id never becomes a live destination, and vice versa
    if conn.status != "ACTIVE":
        return no("target_unavailable")
    if not (conn.generation == post.target_connection_generation == task.connection_generation):
        return no("connection_generation_changed")
    if conn.environment == "live" and not live_publishing_enabled:
        return no("live_publishing_disabled")
    if provider_mode is not None and conn.environment != provider_mode:
        return no("environment_mismatch")
    if deadline is not None and now > deadline:
        return no("missed_deadline")
    if (gate_at or post.scheduled_at) > now:
        return no("not_due")
    return Eligibility(True)


# How the dispatcher reacts to each reason (see docs/instagram/dispatch.md, "Transitions"):
# STALE: the action was made for an older state; close it, leave the post alone (the user's change
# already decided the post's state). BLOCK: the destination cannot be used; BLOCKED_AUTH (recoverable
# before the deadline). WAIT: try again later without spending an attempt. REVIEW: an operator must look.
STALE_REASONS = frozenset({"wrong_post", "not_pending", "stale_generation", "stale_revision"})
BLOCK_REASONS = frozenset({"target_missing", "target_changed", "target_not_schedulable", "target_unavailable",
                           "connection_generation_changed", "environment_mismatch", "live_publishing_disabled"})
WAIT_REASONS = frozenset({"not_due", "target_temporarily_unavailable"})
REVIEW_REASONS = frozenset({"approval_missing", "schedule_incomplete", "destination_not_approved"})


def refine(result: Eligibility, conn: InstagramConnection | None) -> Eligibility:
    """A connection that is only TEMPORARILY unavailable (health check outage) is a wait, not a block:
    no blind failure, no credential change, bounded by the lateness deadline."""
    if result.reason == "target_unavailable" and conn is not None and conn.status == "TEMP_UNAVAILABLE":
        return Eligibility(False, "target_temporarily_unavailable")
    return result
