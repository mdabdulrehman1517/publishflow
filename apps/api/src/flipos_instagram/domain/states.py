"""The one shared post state machine: legal transitions, terminal states, recovery actions.

Everything that changes ``scheduled_posts.status`` (API now, worker later) must go through
``find_transition``. Approval applies to an exact revision (see ``scheduled_posts.approved_revision_no``).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class PostStatus(StrEnum):
    DRAFT = "DRAFT"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    PENDING = "PENDING"
    QUEUED = "QUEUED"
    PREPARING = "PREPARING"
    READY = "READY"
    PUBLISHING = "PUBLISHING"
    PUBLISHED = "PUBLISHED"
    RETRY_WAIT = "RETRY_WAIT"
    BLOCKED_AUTH = "BLOCKED_AUTH"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    MISSED = "MISSED"
    UNKNOWN_PUBLISH = "UNKNOWN_PUBLISH"
    # Prompt 5 (local dispatch). PREPARED: the stored revision and its verified assets were checked by
    # the LOCAL preparation handler; the final handoff stays closed until the database due instant.
    # Deliberately NOT ``READY`` (which Prompt 6 reserves for "the provider finished processing a real
    # container"). AWAITING_PUBLISHER: the due gate opened and the post was handed to the (future)
    # publisher. Nothing was sent anywhere; this is never PUBLISHED.
    PREPARED = "PREPARED"
    AWAITING_PUBLISHER = "AWAITING_PUBLISHER"
    # Prompt 6: authoritative, container-specific evidence says the post WAS published, but no media id
    # could be recovered. Never set from client input; only a system evidence transition leaves it (to
    # PUBLISHED, after a reliable id recovery).
    PUBLISHED_ID_PENDING = "PUBLISHED_ID_PENDING"


S = PostStatus

# Statuses a row may hold without a target identity and a schedule time (DB CHECK mirrors this).
UNSCHEDULED_STATUSES = frozenset({S.DRAFT, S.AWAITING_APPROVAL, S.CANCELLED})

# No outgoing transition at all.
TERMINAL_STATUSES = frozenset({S.PUBLISHED, S.CANCELLED, S.FAILED})
# (PUBLISHED_ID_PENDING is not terminal: a later system read may recover the id and move it to PUBLISHED.)

# Statuses in which the caption/revision may be edited. Prompt 4: a saved schedule (PENDING) or a post
# awaiting review may be edited too; the edit is re-validated, makes a new revision and a new schedule
# generation, and resets any approval (see services/drafts.update_draft). Nothing later is editable.
# Prompt 5: the same rules apply while the dispatcher holds the post (queued, preparing locally,
# prepared and waiting for the due gate, or waiting for a retry). An edit or reschedule there makes a
# new revision AND a new schedule generation, sends the post back to PENDING (or AWAITING_APPROVAL) and
# supersedes every open dispatch action, so the old revision can never be handed off.
DISPATCH_HELD_STATUSES = frozenset({S.QUEUED, S.PREPARING, S.PREPARED, S.RETRY_WAIT})
EDITABLE_STATUSES = frozenset({S.DRAFT, S.AWAITING_APPROVAL, S.PENDING}) | DISPATCH_HELD_STATUSES
SCHEDULED_EDIT_STATUSES = frozenset({S.AWAITING_APPROVAL, S.PENDING}) | DISPATCH_HELD_STATUSES
RESCHEDULABLE_STATUSES = frozenset({S.AWAITING_APPROVAL, S.PENDING, S.BLOCKED_AUTH}) | DISPATCH_HELD_STATUSES
# Unsent scheduled work: subject to the lateness deadline (becomes MISSED once it has passed).
# Prompt 6: AWAITING_PUBLISHER is provably unsent too (no publish intent can exist in it: the intent and
# the move to PUBLISHING are one transaction). The missed pass applies it only to posts authorized for
# simulated publishing; a Phase 5 handoff record is left exactly as it was.
UNSENT_STATUSES = frozenset({S.PENDING, S.BLOCKED_AUTH, S.AWAITING_PUBLISHER}) | DISPATCH_HELD_STATUSES
# Possibly sent, or sent: never re-driven by any scanner, retry, resume or watchdog. Reads only.
QUARANTINED_STATUSES = frozenset({S.PUBLISHING, S.UNKNOWN_PUBLISH, S.PUBLISHED_ID_PENDING})
# Prompt 6: once a publish intent was committed for a logical post, these are the ONLY statuses it may
# ever hold again (a DB trigger enforces it too). No edit, cancel, reschedule, retry, recovery, import or
# reconnect can move it back into scheduling.
POST_INTENT_STATUSES = frozenset({S.PUBLISHING, S.UNKNOWN_PUBLISH, S.PUBLISHED_ID_PENDING, S.PUBLISHED})


@dataclass(frozen=True)
class Transition:
    action: str
    source: PostStatus
    target: PostStatus
    actor: str  # "user" (HTTP API) or "system" (worker/reconciler, later phases)
    permission: str | None  # permission action required of a user actor
    leaves_draft: bool = False  # needs schedulability validation (identity, media, time)


T = Transition
TRANSITIONS: tuple[Transition, ...] = (
    # --- user-driven -------------------------------------------------------------------------
    T("request_approval", S.DRAFT, S.AWAITING_APPROVAL, "user", "post.submit", True),
    T("schedule", S.DRAFT, S.PENDING, "user", "post.schedule", True),
    T("withdraw", S.AWAITING_APPROVAL, S.DRAFT, "user", "post.submit"),
    T("reject", S.AWAITING_APPROVAL, S.DRAFT, "user", "post.approve"),
    T("approve", S.AWAITING_APPROVAL, S.PENDING, "user", "post.approve", True),
    T("unschedule", S.PENDING, S.DRAFT, "user", "post.schedule"),
    T("cancel", S.DRAFT, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.AWAITING_APPROVAL, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.PENDING, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.QUEUED, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.READY, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.RETRY_WAIT, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.BLOCKED_AUTH, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.NEEDS_REVIEW, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.MISSED, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.PREPARING, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.PREPARED, S.CANCELLED, "user", "post.cancel"),
    T("cancel", S.AWAITING_PUBLISHER, S.CANCELLED, "user", "post.cancel"),
    T("unschedule", S.QUEUED, S.DRAFT, "user", "post.schedule"),
    T("unschedule", S.PREPARING, S.DRAFT, "user", "post.schedule"),
    T("unschedule", S.PREPARED, S.DRAFT, "user", "post.schedule"),
    T("unschedule", S.RETRY_WAIT, S.DRAFT, "user", "post.schedule"),
    # recovery actions
    # Re-entering PENDING revalidates destination identity+generation, media and time (leaves_draft).
    T("resume_after_reconnect", S.BLOCKED_AUTH, S.PENDING, "user", "post.schedule", True),
    T("resolve_to_pending", S.NEEDS_REVIEW, S.PENDING, "user", "post.resolve", True),
    T("resolve_to_draft", S.NEEDS_REVIEW, S.DRAFT, "user", "post.resolve"),
    T("reschedule", S.MISSED, S.DRAFT, "user", "post.schedule"),
    # Prompt 6: the former user reconciliation assertions (reconcile_published / _inconclusive / _failed)
    # are REMOVED: no client-provided claim may mark a post published or failed, and nothing may move a
    # post with a publish intent back to review or scheduling. Operators request read-only reconciliation
    # through POST .../reconcile (it schedules provider reads and records review notes only).
    # --- system-driven (no HTTP route in this phase) ------------------------------------------
    T("enqueue", S.PENDING, S.QUEUED, "system", None),
    T("miss", S.PENDING, S.MISSED, "system", None),
    T("requeue_lost_lease", S.QUEUED, S.PENDING, "system", None),
    T("start_preparing", S.QUEUED, S.PREPARING, "system", None),
    T("prepared", S.PREPARING, S.READY, "system", None),
    T("prepare_retry", S.PREPARING, S.RETRY_WAIT, "system", None),
    T("prepare_blocked_auth", S.PREPARING, S.BLOCKED_AUTH, "system", None),
    T("prepare_needs_review", S.PREPARING, S.NEEDS_REVIEW, "system", None),
    T("prepare_failed", S.PREPARING, S.FAILED, "system", None),
    # Prompt 6: the old READY->PUBLISHING and PUBLISHING->RETRY_WAIT/BLOCKED_AUTH/FAILED placeholders are
    # removed. After the intent commit there is no way back into scheduling (see POST_INTENT_STATUSES).
    T("start_publishing", S.AWAITING_PUBLISHER, S.PUBLISHING, "system", None),   # intent committed
    T("publish_succeeded", S.PUBLISHING, S.PUBLISHED, "system", None),          # valid success payload
    T("publish_unknown", S.PUBLISHING, S.UNKNOWN_PUBLISH, "system", None),      # ambiguous / sender lost
    T("publish_confirmed_id_pending", S.PUBLISHING, S.PUBLISHED_ID_PENDING, "system", None),
    T("reconcile_published", S.UNKNOWN_PUBLISH, S.PUBLISHED, "system", None),   # evidence + media id
    T("reconcile_id_pending", S.UNKNOWN_PUBLISH, S.PUBLISHED_ID_PENDING, "system", None),
    T("id_recovered", S.PUBLISHED_ID_PENDING, S.PUBLISHED, "system", None),
    # pre-intent provider work (provably unsent): blocked, review, missed
    T("prepare_blocked_auth", S.AWAITING_PUBLISHER, S.BLOCKED_AUTH, "system", None),
    T("provider_needs_review", S.PREPARED, S.NEEDS_REVIEW, "system", None),
    T("provider_needs_review", S.AWAITING_PUBLISHER, S.NEEDS_REVIEW, "system", None),
    T("miss", S.AWAITING_PUBLISHER, S.MISSED, "system", None),
    T("retry_resume", S.RETRY_WAIT, S.QUEUED, "system", None),
    T("retry_exhausted", S.RETRY_WAIT, S.FAILED, "system", None),
    T("retry_needs_review", S.RETRY_WAIT, S.NEEDS_REVIEW, "system", None),
    # --- Prompt 5: local dispatch (simulated preparation and due handoff; no provider writes) ---------
    T("requeue_lost_claim", S.PREPARING, S.QUEUED, "system", None),       # expired lease recovered
    T("prepared_locally", S.PREPARING, S.PREPARED, "system", None),       # local checks passed early
    T("handoff", S.PREPARED, S.AWAITING_PUBLISHER, "system", None),       # due gate opened (DB time)
    T("prepare_blocked_auth", S.QUEUED, S.BLOCKED_AUTH, "system", None),
    T("prepare_blocked_auth", S.PENDING, S.BLOCKED_AUTH, "system", None),
    T("prepare_blocked_auth", S.PREPARED, S.BLOCKED_AUTH, "system", None),
    T("prepare_blocked_auth", S.RETRY_WAIT, S.BLOCKED_AUTH, "system", None),
    T("miss", S.QUEUED, S.MISSED, "system", None),
    T("miss", S.PREPARING, S.MISSED, "system", None),
    T("miss", S.PREPARED, S.MISSED, "system", None),
    T("miss", S.RETRY_WAIT, S.MISSED, "system", None),
    T("miss", S.BLOCKED_AUTH, S.MISSED, "system", None),
    T("delivery_needs_review", S.QUEUED, S.NEEDS_REVIEW, "system", None),  # delivery attempts exhausted
    T("delivery_needs_review", S.PREPARED, S.NEEDS_REVIEW, "system", None),
)

# Which step a RETRY_WAIT post resumes at. UNKNOWN_PUBLISH is deliberately absent:
# it can never resume normal dispatch.
RESUME_STEPS = frozenset({"PREPARE", "CREATE_CONTAINER", "POLL_CONTAINER", "PUBLISH"})
# (Prompt 6 provider steps never put the POST in RETRY_WAIT: their own action waits, with an exact
# persisted work identity, while the post stays PREPARED/AWAITING_PUBLISHER. PUBLISH is never resumed
# after an intent exists; only RECONCILE reads run then.)

# Human-readable recovery action per non-happy status (for the UI and runbook).
RECOVERY_ACTIONS: dict[PostStatus, tuple[str, ...]] = {
    S.RETRY_WAIT: ("wait for retry", "cancel"),
    S.BLOCKED_AUTH: ("resume_after_reconnect", "cancel"),
    S.NEEDS_REVIEW: ("resolve_to_pending", "resolve_to_draft", "cancel"),
    S.MISSED: ("reschedule", "cancel"),
    S.UNKNOWN_PUBLISH: ("request read-only reconciliation", "add a review note (no state change)"),
    S.PUBLISHED_ID_PENDING: ("request read-only reconciliation (id recovery)",),
    S.PUBLISHING: ("wait: the final request is in flight",),
    S.FAILED: ("duplicate as new draft (no state change on the failed post)",),
}


def transitions_from(status: PostStatus) -> tuple[Transition, ...]:
    return tuple(t for t in TRANSITIONS if t.source == status)


def find_transition(source: PostStatus, action: str) -> Transition | None:
    for t in TRANSITIONS:
        if t.source == source and t.action == action:
            return t
    return None


def user_actions_from(status: PostStatus) -> tuple[str, ...]:
    return tuple(t.action for t in transitions_from(status) if t.actor == "user")
