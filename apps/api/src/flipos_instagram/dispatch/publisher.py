"""Publishing engine for the one configured target: the local simulator, or Instagram when real publishing is
fully configured and switched on (Settings.publish_target). Both use this same code path and rules. It extends the Phase 5 dispatcher at its existing boundary: the
same durable actions, outbox, leases, fences and database clock. There is no second scheduler.

Plan (the sweep's ``publish_pass``). A post authorized for simulated publishing (``publish_mode``, bound to
its schedule generation when preparation completed) gets ``publish_next_at``. The planner derives the ONE next
piece of work from persisted container/intent state. It inserts it as a dispatch action with an exact
``work_key``:

  CREATE_CONTAINER ``c{ordinal}.b{build}``    one container build (0 = parent/single, 1..n = carousel children)
  POLL_CONTAINER   ``c{ordinal}.b{build}.p{n}`` the n-th status read of that build (bounded)
  PUBLISH          ``p{build}``               the final publish of the parent build (at/after the due instant)
  RECONCILE        ``r{n}``                   the n-th read-only reconciliation read (bounded budget)

A build is replaced (``build + 1``, bounded) only when it is provably unpublishable: ERROR, EXPIRED, or a
create whose response was lost (an unpublished container is harmless, it expires on its own).

Final intent (the one non-idempotent write):
  1. intent transaction: canonical locks + the destination's quota lock, eligibility re-checked against
     database time, a fresh quota observation, then INSERT the post's only intent (unique per post, ever)
     with a random permit, a quota reservation, and the post -> PUBLISHING with its barrier. Nothing sent.
  2. send transaction: COMMITTED -> SENDING only if the permit, fence and unexpired lease are still ours and
     no pause applies. Otherwise the intent is WITHHELD (provably unsent) and the post is held.
  3. exactly ONE HTTP POST. No retry of any kind.
  4. record keyed on the intent: a valid id -> PUBLISHED. Anything else (timeout, drop, 5xx, malformed,
     even a 4xx) -> UNKNOWN_PUBLISH. Then only reads follow.
A sender that disappears is handled by the watchdog: COMMITTED -> ABANDONED (provably unsent), SENDING ->
UNCERTAIN. Redelivered messages, lease expiry and restarts never produce a second send: claims refuse
posts in PUBLISHING/UNKNOWN_PUBLISH/PUBLISHED_ID_PENDING, and the unique intent cannot be inserted twice.

Reconciliation reads the EXACT container named by the intent (``status_code``). PUBLISHED with a media id
-> PUBLISHED. PUBLISHED without one -> PUBLISHED_ID_PENDING. Anything else is inconclusive and the post
stays held. Nothing here ever re-sends, and no human or client claim can mark a post published.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
from sqlalchemy import and_, func, insert, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..media import attach, delivery
from ..media import storage as st
from ..models import (
    DispatchAction,
    DispatchExecution,
    InstagramConnection,
    PostRevision,
    PublishContainer,
    PublishEvidence,
    PublishIntent,
    PublishQuotaObservation,
    PublishQuotaReservation,
    ScheduledPost,
    UploadAsset,
)
from ..providers import publishing as pub
from ..scheduling import eligibility
from ..settings import get_settings
from . import clock, core, faults
from . import worker as wk

log = logging.getLogger("flipos.dispatch.publisher")

QUOTA_LOCK_NS = 727_006
PROVIDER_STEPS = ("CREATE_CONTAINER", "POLL_CONTAINER", "PUBLISH", "RECONCILE")
PRE_INTENT = ("PREPARED", "AWAITING_PUBLISHER")
HELD = ("UNKNOWN_PUBLISH", "PUBLISHED_ID_PENDING")
PLANNABLE = PRE_INTENT + HELD
_KEY = {
    "CREATE_CONTAINER": re.compile(r"^c(\d{1,2})\.b(\d{1,2})$"),
    "POLL_CONTAINER": re.compile(r"^c(\d{1,2})\.b(\d{1,2})\.p(\d{1,3})$"),
    "PUBLISH": re.compile(r"^p(\d{1,2})$"),
    "RECONCILE": re.compile(r"^r(\d{1,5})$"),
}

_delivery_http = None


def set_delivery_http(factory) -> None:
    """Tests only: how the worker fetches its own internal delivery URL during pre-flight."""
    global _delivery_http
    _delivery_http = factory


def _http():
    if _delivery_http is not None:
        return _delivery_http()
    return httpx.Client(timeout=httpx.Timeout(5.0, read=15.0), follow_redirects=False, trust_env=False)


def authorize_on_prepared(post: ScheduledPost, now: datetime) -> dict:
    """Values PREPARE completion adds when publishing to this post's environment is fully configured. Otherwise it
    adds nothing and the Phase 5 flow is unchanged (historical posts are never authorized retroactively)."""
    s = get_settings()
    if s.publish_config_problem() or post.target_environment != s.publish_target:
        return {}
    return {"publish_mode": s.publish_target, "publish_generation": post.generation, "publish_stage": "authorized",
            "publish_reason": None,
            "publish_next_at": now if s.publish_early_provider_prepare else None}


def on_handoff(post: ScheduledPost, now: datetime) -> dict:
    if post.publish_mode == get_settings().publish_target and post.publish_generation == post.generation:
        return {"publish_next_at": now}
    return {}


# ------------------------------------------------------------------------------------------------ layout
@dataclass(frozen=True)
class Item:
    ordinal: int
    wire_kind: str
    asset_id: uuid.UUID | None
    is_video: bool


def layout(db: Session, post: ScheduledPost) -> tuple[list[Item], str, str]:
    """(items in creation order: carousel children first then the parent, caption, format)."""
    rev = db.execute(select(PostRevision).where(PostRevision.post_id == post.id, PostRevision.client_id == post.client_id,
                                                PostRevision.revision_no == post.current_revision_no)).scalar_one()
    assets = [a for _, a in attach.items_for_revision(db, post.client_id, rev.id)]
    fmt, caption = rev.format, rev.composed_text or ""
    if fmt == "CAROUSEL":
        kids = [Item(i, "CAROUSEL_VIDEO" if a.kind == "VIDEO" else "CAROUSEL_IMAGE", a.id, a.kind == "VIDEO")
                for i, a in enumerate(assets, start=1)]
        return [*kids, Item(0, "CAROUSEL", None, False)], caption, fmt
    kind = {"FEED_IMAGE": "IMAGE", "REEL": "REELS", "STORY": "STORIES"}.get(fmt or "")
    if kind is None or len(assets) != 1:
        return [], caption, fmt or ""
    return [Item(0, kind, assets[0].id, assets[0].kind == "VIDEO")], caption, fmt


def latest_containers(db: Session, post: ScheduledPost, *, lock: bool = False) -> dict[int, PublishContainer]:
    q = (select(PublishContainer).where(PublishContainer.post_id == post.id, PublishContainer.client_id == post.client_id,
                                        PublishContainer.revision_no == post.current_revision_no,
                                        PublishContainer.schedule_generation == post.generation)
         .order_by(PublishContainer.ordinal, PublishContainer.build))
    if lock:
        q = q.with_for_update()
    out: dict[int, PublishContainer] = {}
    for c in db.execute(q.execution_options(populate_existing=True)).scalars():
        out[c.ordinal] = c
    return out


# ------------------------------------------------------------------------------------------------ planner
@dataclass
class Decision:
    kind: str                    # act | wait | review
    step: str | None = None
    work_key: str | None = None
    at: datetime | None = None
    stage: str | None = None
    reason: str | None = None


def decide(db: Session, post: ScheduledPost, now: datetime) -> Decision:
    s = get_settings()
    items, caption, fmt = layout(db, post)
    if not items:
        return Decision("review", reason="media_layout_invalid")
    if fmt == "STORY" and caption.strip():
        return Decision("review", reason="story_caption_not_supported")
    latest = latest_containers(db, post)
    for it in items:
        c = latest.get(it.ordinal)
        if it.ordinal == 0 and it.wire_kind == "CAROUSEL" and c is not None and c.status not in (
                "ERROR", "EXPIRED", "CREATE_UNKNOWN", "CREATING"):
            kids = [latest[k.ordinal].provider_container_id for k in items if k.ordinal > 0]
            if list(c.children or []) != kids:       # a child was rebuilt: the parent must name the new ones
                return _rebuild(it, c, s, "children_rebuilt")
        if c is None:
            return Decision("act", "CREATE_CONTAINER", f"c{it.ordinal}.b1", now, "creating_containers")
        if c.status == "CREATING":
            owner = db.execute(select(DispatchAction.status).where(DispatchAction.id == c.action_id)).scalar_one_or_none()
            if owner in ("QUEUED", "CLAIMED", "RETRY_WAIT"):
                return Decision("wait", stage="creating_containers")
            return _rebuild(it, c, s, "create_owner_closed")
        if c.status in ("CREATE_UNKNOWN", "ERROR", "EXPIRED"):
            return _rebuild(it, c, s, c.status.lower())
        if c.status in ("IN_PROGRESS", "UNKNOWN"):
            if c.polls >= s.publish_max_polls:
                return Decision("review", reason="container_processing_timeout")
            at = now if c.polls == 0 else (c.last_read_at or now) + timedelta(seconds=s.publish_poll_interval_seconds)
            return Decision("act", "POLL_CONTAINER", f"c{it.ordinal}.b{c.build}.p{c.polls + 1}", at, "processing")
        if c.status == "PUBLISHED":
            return Decision("review", reason="container_already_published")
        # FINISHED: next item
    parent = latest[0]
    if post.status == "PREPARED":
        return Decision("wait", stage="ready_waiting_for_due")
    return Decision("act", "PUBLISH", f"p{parent.build}", post.scheduled_at, "ready_waiting_for_due")


def _rebuild(it: Item, c: PublishContainer, s, why: str) -> Decision:
    if c.build >= s.publish_max_container_builds:
        return Decision("review", reason="container_builds_exhausted")
    return Decision("act", "CREATE_CONTAINER", f"c{it.ordinal}.b{c.build + 1}", None, "rebuilding_container",
                    reason=why)


def _queue(db: Session, post: ScheduledPost, step: str, work_key: str, eligible_at: datetime) -> DispatchAction | None:
    row = db.execute(pg_insert(DispatchAction).values(
        client_id=post.client_id, post_id=post.id, revision_no=post.current_revision_no,
        schedule_generation=post.generation, connection_generation=post.target_connection_generation or 0,
        step=step, work_key=work_key, status="QUEUED", delivery_seq=1, deliveries=1, due_at=post.scheduled_at,
        eligible_at=eligible_at,
    ).on_conflict_do_nothing(constraint="uq_dispatch_actions_logical").returning(DispatchAction)).scalar_one_or_none()
    if row is not None:
        core.arm(db, row)
    return row


def _set(db: Session, post: ScheduledPost, **values) -> None:
    db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id, ScheduledPost.client_id == post.client_id)
               .values(updated_at=func.now(), **values))


def _review(db: Session, post: ScheduledPost, reason: str) -> bool:
    moved = core.move(db, post, "provider_needs_review", event="publish.needs_review", dispatch_reason=reason[:48],
                      publish_reason=reason[:48], publish_stage="needs_review", publish_next_at=None,
                      next_action=None, next_action_at=None, details={"reason": reason})
    if moved:
        core.supersede_open_actions(db, post.id, post.client_id, reason)
    return moved is not None


def plan_post(db: Session, post: ScheduledPost, res) -> None:
    """Caller holds the post row lock. Decides and records the ONE next step (or the hold)."""
    s = get_settings()
    now = clock.db_time(db)
    if post.status in HELD:
        if post.reconcile_reads >= post.reconcile_budget:
            _set(db, post, publish_next_at=None, publish_stage="held_reconcile_exhausted")
            return
        if core.pause_reason(db, post):
            _set(db, post, publish_next_at=now + timedelta(seconds=s.publish_quota_defer_seconds))
            return
        key = f"r{post.reconcile_reads + 1}"
        if _queue(db, post, "RECONCILE", key, now) is None:
            open_ = db.execute(select(DispatchAction.status).where(
                DispatchAction.post_id == post.id, DispatchAction.step == "RECONCILE", DispatchAction.work_key == key,
                DispatchAction.schedule_generation == post.generation)).scalar_one_or_none()
            if open_ not in ("QUEUED", "CLAIMED", "RETRY_WAIT"):   # a closed read still counts against the budget
                _set(db, post, reconcile_reads=post.reconcile_reads + 1, publish_next_at=now)
                return
        _set(db, post, publish_next_at=None, publish_stage="reconciling")
        res.publish_planned = getattr(res, "publish_planned", 0) + 1
        return
    if post.status not in PRE_INTENT or post.publish_generation != post.generation:
        _set(db, post, publish_next_at=None)
        return
    reason = core.pause_reason(db, post)
    if reason:
        _set(db, post, publish_next_at=now + timedelta(seconds=max(1.0, s.dispatch_sweep_interval * 2)),
             publish_reason=reason)
        return
    conn = core.destination(db, post)
    now = clock.db_time(db)
    got = core.check(db, post, conn, eligibility.task_for(post), step="CREATE_CONTAINER", phase="sweep", now=now)
    if not got.eligible:
        r = got.reason or "unknown"
        if r == "missed_deadline":
            _set(db, post, publish_next_at=None)               # the missed pass owns it
        elif r in eligibility.WAIT_REASONS:
            _set(db, post, publish_next_at=now + core.backoff(1), publish_reason=r[:48])
        elif r in eligibility.STALE_REASONS:
            _set(db, post, publish_next_at=None)
        elif r in eligibility.BLOCK_REASONS:
            if core.move(db, post, "prepare_blocked_auth", event="dispatch.blocked", dispatch_reason=r[:48],
                         publish_next_at=None, publish_reason=r[:48], next_action=None, next_action_at=None,
                         details={"reason": r}):
                core.supersede_open_actions(db, post.id, post.client_id, "blocked")
        else:
            _review(db, post, r)
        return
    d = decide(db, post, now)
    if d.kind == "review":
        _review(db, post, d.reason or "review")
        return
    if d.kind == "wait":
        _set(db, post, publish_next_at=None, publish_stage=d.stage)
        return
    at = d.at or now
    if at > now and d.step != "PUBLISH":
        _set(db, post, publish_next_at=at, publish_stage=d.stage)    # durable wake-up, nothing parked in Redis
        return
    if _queue(db, post, d.step, d.work_key, at) is None:
        status = db.execute(select(DispatchAction.status).where(
            DispatchAction.post_id == post.id, DispatchAction.revision_no == post.current_revision_no,
            DispatchAction.schedule_generation == post.generation, DispatchAction.step == d.step,
            DispatchAction.work_key == d.work_key)).scalar_one_or_none()
        if status not in ("QUEUED", "CLAIMED", "RETRY_WAIT"):
            _review(db, post, "provider_step_closed")
            return
    _set(db, post, publish_next_at=None, publish_stage=d.stage, publish_reason=d.reason)
    res.publish_planned = getattr(res, "publish_planned", 0) + 1


def publish_pass(db: Session, res) -> None:
    from . import sweep as sw
    s = get_settings()
    if s.publish_config_problem():
        return
    now = clock.db_time(db)
    ids = sw._fair_ids(db, [ScheduledPost.publish_next_at <= now, ScheduledPost.publish_mode == s.publish_target,
                            ScheduledPost.status.in_(PLANNABLE)],
                       ScheduledPost.publish_next_at, batch=s.dispatch_sweep_batch, per_client=s.dispatch_sweep_per_client)
    for post in db.execute(select(ScheduledPost).where(ScheduledPost.id.in_(ids))
                           .order_by(ScheduledPost.publish_next_at, ScheduledPost.id)
                           .with_for_update(skip_locked=True).execution_options(populate_existing=True)).scalars().all():
        if post.publish_next_at is None or post.publish_next_at > clock.db_time(db) or post.status not in PLANNABLE:
            continue
        plan_post(db, post, res)


# ------------------------------------------------------------------------------------------------ helpers
def _evidence(db: Session, post_id, client_id, kind: str, outcome: str, now, **kw) -> int:
    return db.execute(insert(PublishEvidence).values(
        client_id=client_id, post_id=post_id, kind=kind, outcome=outcome[:48], observed_at=now,
        mode=get_settings().publish_target, **kw,
    ).returning(PublishEvidence.id)).scalar_one()


def _finish(db: Session, c: wk.Claim, now, *, code: str | None = None, details: dict | None = None,
            status: str = "SUCCEEDED") -> bool:
    r = db.execute(update(DispatchAction).where(DispatchAction.id == c.action_id, DispatchAction.status == "CLAIMED",
                                                DispatchAction.fence == c.fence)
                   .values(status=status, completed_at=now if status == "SUCCEEDED" else None, lease_owner=None,
                           lease_expires_at=None, last_error_code=code[:48] if code else None, updated_at=func.now()))
    if r.rowcount and status == "SUCCEEDED":
        db.execute(pg_insert(DispatchExecution).values(
            client_id=c.client_id, post_id=c.post_id, revision_no=c.revision_no, schedule_generation=c.generation,
            step=c.step, work_key=c.work_key, action_id=c.action_id, fence=c.fence, mode=get_settings().publish_target,
            observed_at=now, details={"simulated": get_settings().publish_target == "simulated", **(details or {})}).on_conflict_do_nothing(constraint="uq_dispatch_executions_once"))
    return bool(r.rowcount)


def _kick(db: Session, c: wk.Claim, at=None, **values) -> None:
    """Ask the planner to look at the post again (only for the generation this work was for)."""
    db.execute(update(ScheduledPost).where(ScheduledPost.id == c.post_id, ScheduledPost.client_id == c.client_id,
                                           ScheduledPost.generation == c.generation,
                                           ScheduledPost.status.in_(PLANNABLE))
               .values(publish_next_at=at if at is not None else clock.db_time(db), updated_at=func.now(), **values))


def _fenced(db: Session, c: wk.Claim):
    """Canonical locks, then: still our claim? Returns (action, post, conn) or an outcome string."""
    action, post, conn = wk._lock(db, c.action_id, c.client_id)
    if not isinstance(action, DispatchAction) or action.status != "CLAIMED" or action.fence != c.fence:
        return "fenced_out"
    return action, post, conn


def _eligible(db: Session, c: wk.Claim, action, post, conn, now) -> str | None:
    reason = core.pause_reason(db, post)
    got = core.check(db, post, conn, core.task_of(action), step=c.step, phase="complete", now=now)
    if reason and got.eligible:
        got = eligibility.Eligibility(False, reason)
    if got.eligible:
        return None
    return wk._not_eligible(db, action, post, got.reason or "unknown", now)


def _blocked(db_factory, c: wk.Claim, code: str) -> str:
    """The provider rejected the credential: the destination needs a reconnect (pre-intent only)."""
    with db_factory() as db:
        got = _fenced(db, c)
        if isinstance(got, str):
            db.rollback()
            return got
        _action, post, _conn = got
        _finish(db, c, clock.db_time(db), code=code, status="FAILED")
        if post.status in PRE_INTENT and core.move(db, post, "prepare_blocked_auth", event="dispatch.blocked",
                                                    dispatch_reason="provider_auth_rejected",
                                                    publish_reason=code[:48], publish_next_at=None,
                                                    publish_stage="blocked_auth", next_action=None,
                                                    next_action_at=None, details={"code": code}):
            core.supersede_open_actions(db, post.id, post.client_id, "blocked")
        db.commit()
    return f"blocked:{code}"


@dataclass
class Snap:
    post_id: uuid.UUID
    client_id: uuid.UUID
    status: str
    account: str
    environment: str
    token: str
    scheduled_at: datetime


def _snap(db_factory, c: wk.Claim) -> Snap:
    """The destination's credential is decrypted here, used for one exchange and never stored or logged."""
    from ..services import connections as svc
    with db_factory() as db:
        post = db.execute(select(ScheduledPost).where(ScheduledPost.id == c.post_id,
                                                      ScheduledPost.client_id == c.client_id)).scalar_one()
        conn = db.execute(select(InstagramConnection).where(InstagramConnection.id == post.target_connection_id,
                                                            InstagramConnection.client_id == c.client_id)
                          ).scalar_one_or_none()
        token = svc._load_credential(db, svc._ring(), conn) if conn is not None else None
        snap = Snap(post.id, post.client_id, post.status, post.target_account_id or "", post.target_environment or "",
                    token or "", post.scheduled_at)
        db.rollback()
    if not snap.token:
        raise wk.Permanent("credential_missing")
    return snap


def _beat(db_factory, c: wk.Claim, worker: str) -> None:
    if not wk.heartbeat(db_factory, c, worker):
        raise wk.Recoverable("lease_lost")


def _parse(c: wk.Claim) -> tuple[int, ...]:
    m = _KEY[c.step].match(c.work_key or "")
    if not m:
        raise wk.Permanent("invalid_work_key")
    return tuple(int(x) for x in m.groups())


def _closed_stale(db_factory, c: wk.Claim, code: str) -> str:
    with db_factory() as db:
        got = _fenced(db, c)
        if isinstance(got, str):
            db.rollback()
            return got
        _finish(db, c, clock.db_time(db), code=code, status="SUPERSEDED")
        _kick(db, c)
        db.commit()
    return f"stale:{code}"


def _native_audio(db_factory, c: wk.Claim, snap: Snap, cfg: dict | None) -> tuple[str, int, int] | None:
    """Instagram's own audio, chosen in the approved revision. Availability is checked again right before the
    container is created: a track that is gone holds the post for a person, it is never silently dropped."""
    from ..services import connections as svc
    if not cfg or cfg.get("mode") != "instagram":
        return None
    if snap.environment != "live" or not get_settings().instagram_native_audio_enabled:
        raise wk.Permanent("instagram_audio_unavailable")
    with db_factory() as db:
        post = db.execute(select(ScheduledPost).where(ScheduledPost.id == c.post_id)).scalar_one()
        conn = db.execute(select(InstagramConnection).where(InstagramConnection.id == post.target_connection_id,
                                                            InstagramConnection.client_id == c.client_id)).scalar_one()
        token = svc._load_credential(db, svc._ring(), conn, "user")
        db.rollback()
    if not token:
        raise wk.Permanent("instagram_audio_needs_reconnect")
    try:
        _client().audio_info(token=token, account_id=snap.account, audio_id=str(cfg["audio_id"]))
    except pub.PublishError as e:
        if e.category in ("auth", "rejected", "config"):
            raise wk.Permanent("instagram_audio_unavailable") from None
        raise wk.Recoverable(f"audio_{e.code}"[:48]) from None
    return str(cfg["audio_id"]), int(cfg["audio_volume"]), int(cfg["video_volume"])


def _client() -> pub.GraphPublishClient:
    try:
        return pub.get_client()
    except pub.PublishDisabled as e:
        raise wk.Recoverable(e.reason) from None


# ------------------------------------------------------------------------------------------------ create
def _create(db_factory, c: wk.Claim, worker: str) -> str:
    s = get_settings()
    ordinal, build = _parse(c)
    snap = _snap(db_factory, c)
    with db_factory() as db:
        post = db.execute(select(ScheduledPost).where(ScheduledPost.id == c.post_id)).scalar_one()
        items, caption, _fmt = layout(db, post)
        audio_cfg = db.execute(select(PostRevision.audio).where(
            PostRevision.post_id == post.id, PostRevision.client_id == post.client_id,
            PostRevision.revision_no == c.revision_no)).scalar_one()
        item = next((i for i in items if i.ordinal == ordinal), None)
        latest = latest_containers(db, post)
        existing = db.execute(select(PublishContainer).where(
            PublishContainer.post_id == c.post_id, PublishContainer.revision_no == c.revision_no,
            PublishContainer.schedule_generation == c.generation, PublishContainer.ordinal == ordinal,
            PublishContainer.build == build)).scalar_one_or_none()
        children: list[str] = []
        if item is not None and item.wire_kind == "CAROUSEL":
            kids = [latest.get(i.ordinal) for i in items if i.ordinal > 0]
            if any(k is None or k.status != "FINISHED" for k in kids):
                item = None
            else:
                children = [k.provider_container_id for k in kids]
        asset = db.get(UploadAsset, item.asset_id) if item is not None and item.asset_id else None
        db.expunge_all()     # keep the loaded values (rollback would expire them)
        db.rollback()
    if item is None:
        return _closed_stale(db_factory, c, "plan_changed")
    if existing is not None and not (existing.status == "CREATING" and (existing.error_code or "").startswith("unsent:")):
        # An earlier attempt of this exact build may have reached the provider: never re-create the same
        # build. Mark it unknown; the planner builds b+1 (an unpublished container is harmless).
        with db_factory() as db:
            got = _fenced(db, c)
            if isinstance(got, str):
                db.rollback()
                return got
            now = clock.db_time(db)
            if existing.status == "CREATING":
                db.execute(update(PublishContainer).where(PublishContainer.id == existing.id,
                                                          PublishContainer.status == "CREATING")
                           .values(status="CREATE_UNKNOWN", error_code="attempt_interrupted", updated_at=func.now()))
            _finish(db, c, now, code="create_outcome_unknown")
            _kick(db, c)
            db.commit()
        return "create_outcome_unknown"
    url = None
    live = s.publish_target == "live"
    if asset is not None:
        with db_factory() as db:
            try:
                grant = (delivery.issue_live if live else delivery.issue_internal)(
                    db, st.get_storage(), client_id=c.client_id, asset_id=asset.id)
            except st.StorageError:
                raise wk.Recoverable("storage_unavailable") from None
            except delivery.DeliveryError as e:
                raise wk.Permanent(e.code) from None
            finally:
                db.rollback()
        try:
            with _http() as http:
                budget = max(5.0, s.dispatch_lease_seconds * 0.6)
                if live:
                    delivery.verify_live(grant, http, st.get_storage(), deadline_s=budget)
                else:
                    delivery.verify_stream(grant, http, origin=s.media_internal_base_url, deadline_s=budget)
        except delivery.DeliveryError as e:
            if e.code in ("delivery_unreachable", "delivery_too_slow", "delivery_truncated", "delivery_expired"):
                raise wk.Recoverable(e.code) from None
            raise wk.Permanent(e.code) from None
        url = grant.url
        _beat(db_factory, c, worker)
    audio = _native_audio(db_factory, c, snap, audio_cfg) if item.wire_kind == "REELS" else None
    # Own the build durably BEFORE the request leaves (a crash after this point is 'maybe created').
    with db_factory() as db:
        got = _fenced(db, c)
        if isinstance(got, str):
            db.rollback()
            return got
        action, post, conn = got
        now = clock.db_time(db)
        out = _eligible(db, c, action, post, conn, now)
        if out:
            db.commit()
            return out
        row = db.execute(pg_insert(PublishContainer).values(
            client_id=c.client_id, post_id=c.post_id, revision_no=c.revision_no, schedule_generation=c.generation,
            ordinal=ordinal, build=build, wire_kind=item.wire_kind, asset_id=asset.id if asset else None,
            asset_sha256=asset.sha256 if asset else None, provider_environment=snap.environment,
            provider_account_id=snap.account, connection_id=post.target_connection_id,
            connection_generation=post.target_connection_generation, children=children, status="CREATING",
            action_id=c.action_id,
        ).on_conflict_do_update(constraint="uq_publish_containers_build",
                                set_={"error_code": None, "action_id": c.action_id},
                                where=and_(PublishContainer.status == "CREATING",
                                           PublishContainer.error_code.like("unsent:%")))
            .returning(PublishContainer.id)).scalar_one_or_none()
        if row is None:
            db.rollback()
            return _closed_stale(db_factory, c, "build_already_attempted")
        db.commit()
    spec = pub.CreateSpec(wire_kind=item.wire_kind, media_url=url, media_is_video=bool(asset and asset.kind == "VIDEO"),
                          caption=(caption or None) if ordinal == 0 and item.wire_kind != "STORIES" else None,
                          children=tuple(children), audio=audio)
    started = time.monotonic()
    try:
        cid, err = _client().create_container(token=snap.token, account_id=snap.account, spec=spec), None
    except pub.PublishError as e:
        cid, err = None, e
    latency = int((time.monotonic() - started) * 1000)
    with db_factory() as db:
        now = clock.db_time(db)
        if cid is not None:
            db.execute(update(PublishContainer).where(PublishContainer.id == row).values(
                status=func.coalesce(func.nullif(PublishContainer.status, "CREATING"), "IN_PROGRESS"),
                provider_container_id=cid, provider_created_at=now, error_code=None, updated_at=func.now()))
            _evidence(db, c.post_id, c.client_id, "CREATE", "created", now, container_id=row, action_id=c.action_id,
                      fence=c.fence, latency_ms=latency, details={"ordinal": ordinal, "build": build})
            _finish(db, c, now, details={"ordinal": ordinal, "build": build})
            _kick(db, c, publish_stage="processing", publish_reason=None)
            db.commit()
            return "container_created"
        _evidence(db, c.post_id, c.client_id, "CREATE", err.code, now, container_id=row, action_id=c.action_id,
                  fence=c.fence, latency_ms=latency, details={"category": err.category, "sent": err.sent})
        refused = err.sent == "not_sent" or (err.sent == "delivered" and err.category in ("auth", "rate_limited",
                                                                                          "rejected"))
        if refused:
            db.execute(update(PublishContainer).where(PublishContainer.id == row, PublishContainer.status == "CREATING")
                       .values(error_code=f"unsent:{err.code}"[:48], updated_at=func.now()))
            db.commit()
            if err.category == "auth":
                return _blocked(db_factory, c, err.code)
            if err.category == "rejected" or err.category == "config":
                raise wk.Permanent(f"provider_rejected:{err.code}"[:48])
            raise wk.Recoverable(err.code)
        # maybe created (timeout, dropped response, 5xx, malformed answer): never reuse this build
        db.execute(update(PublishContainer).where(PublishContainer.id == row, PublishContainer.status == "CREATING")
                   .values(status="CREATE_UNKNOWN", error_code=err.code, updated_at=func.now()))
        _finish(db, c, now, code="create_outcome_unknown")
        _kick(db, c)
        db.commit()
    return "create_outcome_unknown"


# ------------------------------------------------------------------------------------------------ poll
def _poll(db_factory, c: wk.Claim, worker: str) -> str:
    ordinal, build, n = _parse(c)
    snap = _snap(db_factory, c)
    with db_factory() as db:
        cont = db.execute(select(PublishContainer).where(
            PublishContainer.post_id == c.post_id, PublishContainer.revision_no == c.revision_no,
            PublishContainer.schedule_generation == c.generation, PublishContainer.ordinal == ordinal,
            PublishContainer.build == build)).scalar_one_or_none()
        db.expunge_all()
        db.rollback()
    if cont is None or cont.status not in ("IN_PROGRESS", "UNKNOWN") or cont.polls != n - 1:
        return _closed_stale(db_factory, c, "poll_not_needed")
    started = time.monotonic()
    try:
        state, err = _client().container_status(token=snap.token, container_id=cont.provider_container_id), None
    except pub.PublishError as e:
        state, err = None, e
    if err is not None and err.category == "auth":
        return _blocked(db_factory, c, err.code)
    if err is not None and err.retryable_read:
        raise wk.Recoverable(err.code)
    observed = state.status if state else "UNKNOWN"
    with db_factory() as db:
        got = _fenced(db, c)
        if isinstance(got, str):
            db.rollback()
            return got
        now = clock.db_time(db)
        db.execute(update(PublishContainer).where(PublishContainer.id == cont.id).values(
            status=observed, provider_status=observed if state else None, polls=PublishContainer.polls + 1,
            last_read_at=now, finished_at=now if observed == "FINISHED" else None,
            error_code=err.code if err else None, updated_at=func.now()))
        _evidence(db, c.post_id, c.client_id, "STATUS_READ", observed.lower() if state else err.code, now,
                  container_id=cont.id, provider_status=observed if state else None, action_id=c.action_id,
                  fence=c.fence, latency_ms=int((time.monotonic() - started) * 1000))
        _finish(db, c, now, details={"ordinal": ordinal, "build": build, "observed": observed})
        _kick(db, c)
        db.commit()
    return f"polled:{observed.lower()}"


# ------------------------------------------------------------------------------------------------ quota
def _quota_lock(db: Session, environment: str, account: str) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:ns, hashtext(:k))"),
               {"ns": QUOTA_LOCK_NS, "k": f"{environment}|{account}"})


def quota_available(db: Session, environment: str, account: str, now: datetime) -> tuple[int | None, str]:
    """(available, reason). Coordinated per (provider environment, account) across every client and
    worker: the caller holds the destination's quota lock. Unknown/stale/malformed -> (None, reason)."""
    s = get_settings()
    obs = db.execute(select(PublishQuotaObservation).where(
        PublishQuotaObservation.provider_environment == environment,
        PublishQuotaObservation.provider_account_id == account)
        .order_by(PublishQuotaObservation.observed_at.desc(), PublishQuotaObservation.id.desc()).limit(1)
    ).scalar_one_or_none()
    if obs is None:
        return None, "quota_unknown"
    if obs.outcome != "ok":
        return None, obs.outcome[:48]
    if obs.observed_at < now - timedelta(seconds=s.publish_quota_max_age_seconds):
        return None, "quota_stale"
    window = timedelta(seconds=obs.quota_duration_s or 86400)
    R = PublishQuotaReservation
    local = db.execute(select(func.count()).select_from(R).where(
        R.provider_environment == environment, R.provider_account_id == account,
        or_(and_(R.status.in_(("HELD", "UNCERTAIN")), R.reserved_at > now - window),
            and_(R.status == "CONSUMED", R.resolved_at > obs.observed_at)))).scalar_one()
    return obs.quota_total - obs.quota_usage - local, "ok"


def _observe_quota(db_factory, snap: Snap) -> str:
    try:
        q, outcome = _client().quota(token=snap.token, account_id=snap.account), "ok"
    except pub.PublishError as e:
        q = None
        outcome = "quota_shape_changed" if e.category == "malformed" else (
            "quota_auth_rejected" if e.category == "auth" else "quota_unavailable")
    with db_factory() as db:
        now = clock.db_time(db)
        db.execute(insert(PublishQuotaObservation).values(
            provider_environment=snap.environment, provider_account_id=snap.account, outcome=outcome,
            quota_usage=q.usage if q else None, quota_total=q.total if q else None,
            quota_duration_s=q.duration_s if q else None, observed_at=now))
        _evidence(db, snap.post_id, snap.client_id, "QUOTA_READ", outcome, now,
                  details={"usage": q.usage, "total": q.total} if q else {})
        db.commit()
    return outcome


def _defer(db_factory, c: wk.Claim, reason: str) -> str:
    """Wait without spending the send: the same action is re-armed later (bounded by the deadline)."""
    s = get_settings()
    with db_factory() as db:
        got = _fenced(db, c)
        if isinstance(got, str):
            db.rollback()
            return got
        _a, post, _conn = got
        now = clock.db_time(db)
        db.execute(update(DispatchAction).where(DispatchAction.id == c.action_id, DispatchAction.fence == c.fence)
                   .values(status="RETRY_WAIT", next_attempt_at=now + timedelta(seconds=s.publish_quota_defer_seconds),
                           last_error_code=reason[:48], lease_owner=None, lease_expires_at=None, updated_at=func.now()))
        _set(db, post, publish_reason=reason[:48], publish_stage="quota_deferred" if reason.startswith("quota")
             else post.publish_stage)
        db.commit()
    return f"deferred:{reason}"


# ------------------------------------------------------------------------------------------------ publish
def _publish(db_factory, c: wk.Claim, worker: str) -> str:
    s = get_settings()
    (build,) = _parse(c)
    snap = _snap(db_factory, c)
    with db_factory() as db:
        post = db.execute(select(ScheduledPost).where(ScheduledPost.id == c.post_id)).scalar_one()
        parent = latest_containers(db, post).get(0)
        db.expunge_all()
        db.rollback()
    if parent is None or parent.build != build or parent.status != "FINISHED":
        return _closed_stale(db_factory, c, "parent_not_ready")
    client = _client()
    # Pre-flight READS (no intent yet; nothing irreversible): the exact parent is still publishable, and
    # a fresh quota observation exists for this destination.
    try:
        state = client.container_status(token=snap.token, container_id=parent.provider_container_id)
    except pub.PublishError as e:
        if e.category == "auth":
            return _blocked(db_factory, c, e.code)
        raise wk.Recoverable(f"preflight_{e.code}"[:48]) from None
    if state.status != "FINISHED":
        with db_factory() as db:
            now = clock.db_time(db)
            db.execute(update(PublishContainer).where(PublishContainer.id == parent.id).values(
                status=state.status, provider_status=state.status, last_read_at=now, updated_at=func.now()))
            _evidence(db, c.post_id, c.client_id, "STATUS_READ", f"preflight_{state.status.lower()}", now,
                      container_id=parent.id, provider_status=state.status, action_id=c.action_id, fence=c.fence)
            db.commit()
        return _closed_stale(db_factory, c, f"parent_{state.status.lower()}")
    outcome = _observe_quota(db_factory, snap)
    if outcome == "quota_auth_rejected":
        return _blocked(db_factory, c, outcome)
    if outcome != "ok":
        return _defer(db_factory, c, outcome)
    _beat(db_factory, c, worker)
    # 1. INTENT (one transaction; nothing is sent here)
    permit = uuid.uuid4()
    with db_factory() as db:
        got = _fenced(db, c)
        if isinstance(got, str):
            db.rollback()
            return got
        action, post, conn = got
        now = clock.db_time(db)
        out = _eligible(db, c, action, post, conn, now)
        if out:
            db.commit()
            return out
        if action.lease_expires_at <= now:
            db.rollback()
            return "lease_expired"
        cur = latest_containers(db, post, lock=True).get(0)
        if cur is None or cur.id != parent.id or cur.status != "FINISHED":
            db.rollback()
            return _closed_stale(db_factory, c, "parent_changed")
        _quota_lock(db, snap.environment, snap.account)
        now = clock.db_time(db)
        available, why = quota_available(db, snap.environment, snap.account, now)
        if available is None or available <= 0:
            db.rollback()
            return _defer(db_factory, c, why if available is None else "quota_exhausted")
        obs_window = db.execute(select(PublishQuotaObservation.quota_duration_s).where(
            PublishQuotaObservation.provider_environment == snap.environment,
            PublishQuotaObservation.provider_account_id == snap.account)
            .order_by(PublishQuotaObservation.observed_at.desc()).limit(1)).scalar_one_or_none()
        db.execute(insert(PublishQuotaReservation).values(
            client_id=c.client_id, post_id=c.post_id, provider_environment=snap.environment,
            provider_account_id=snap.account, status="HELD", window_s=obs_window or 86400, reserved_at=now))
        intent_id = db.execute(insert(PublishIntent).values(
            client_id=c.client_id, post_id=c.post_id, revision_no=c.revision_no, schedule_generation=c.generation,
            provider_environment=snap.environment, provider_account_id=snap.account, connection_id=post.target_connection_id,
            connection_generation=post.target_connection_generation, container_id=parent.id,
            provider_container_id=parent.provider_container_id, action_id=c.action_id, fence=c.fence, permit=permit,
            sender=worker[:80], status="COMMITTED", committed_at=now).returning(PublishIntent.id)).scalar_one()
        moved = core.move(db, post, "start_publishing", event="publish.intent_committed", publish_barrier_at=now,
                          publish_stage="intent_committed", publish_reason=None, publish_next_at=None,
                          next_action=None, next_action_at=None,
                          details={"intent_id": str(intent_id), "action_id": str(c.action_id), "fence": c.fence})
        if moved is None:
            db.rollback()
            return "intent_not_committed"
        db.commit()
    faults.hit("worker.after_intent", post_id=c.post_id, step=c.step, action_id=c.action_id)
    # 2. SEND AUTHORITY: COMMITTED -> SENDING, only while permit, fence and lease are ours and no pause applies.
    with db_factory() as db:
        action, post, _conn = wk._lock(db, c.action_id, c.client_id)
        intent = db.execute(select(PublishIntent).where(PublishIntent.id == intent_id).with_for_update()
                            .execution_options(populate_existing=True)).scalar_one()
        now = clock.db_time(db)
        pause = core.pause_reason(db, post)
        why = None
        if intent.status != "COMMITTED" or intent.permit != permit:
            why = "send_authority_lost"
        elif not isinstance(action, DispatchAction) or action.status != "CLAIMED" or action.fence != c.fence:
            why = "fenced_out"
        elif action.lease_expires_at <= now:
            why = "lease_expired"
        elif pause:
            why = pause
        elif post.status != "PUBLISHING":
            why = "post_moved"
        if why is None:
            db.execute(update(PublishIntent).where(PublishIntent.id == intent_id, PublishIntent.status == "COMMITTED",
                                                   PublishIntent.permit == permit)
                       .values(status="SENDING", send_started_at=now, updated_at=func.now()))
            db.execute(update(DispatchAction).where(DispatchAction.id == c.action_id, DispatchAction.fence == c.fence)
                       .values(lease_expires_at=now + timedelta(seconds=s.dispatch_lease_seconds), updated_at=func.now()))
            _set(db, post, publish_stage="sending")
            db.commit()
        else:
            if intent.status == "COMMITTED":
                _withhold(db, post, intent, why, now)
                if isinstance(action, DispatchAction) and action.status == "CLAIMED" and action.fence == c.fence:
                    _finish(db, c, now, code="send_withheld", status="FAILED")
                db.commit()
            else:
                db.rollback()
            return f"withheld:{why}"
    faults.hit("worker.before_send", post_id=c.post_id, step=c.step, action_id=c.action_id)
    # 3. exactly ONE request
    started = time.monotonic()
    try:
        media_id, err = client.publish(token=snap.token, account_id=snap.account,
                                       container_id=parent.provider_container_id), None
    except pub.PublishError as e:
        media_id, err = None, e
    latency = int((time.monotonic() - started) * 1000)
    faults.hit("worker.after_send", post_id=c.post_id, step=c.step, action_id=c.action_id)
    # 4. record, keyed on the intent (not on the fence: the send already happened)
    out = record_publish(db_factory, c, intent_id, media_id, err, latency)
    if out == "published" and snap.environment == "live":
        _record_permalink(db_factory, c, client, snap, media_id)
    return out


def _record_permalink(db_factory, c: wk.Claim, client, snap: Snap, media_id: str) -> None:
    """Best effort, after the outcome is already recorded: the link a person opens to see the real post."""
    try:
        info = client.media_info(token=snap.token, media_id=media_id)
    except pub.PublishError as e:
        log.info("permalink not read code=%s", e.code)
        return
    if info.permalink:
        with db_factory() as db:
            _evidence(db, c.post_id, c.client_id, "STATUS_READ", "permalink", clock.db_time(db),
                      provider_media_id=media_id, details={"permalink": info.permalink})
            db.commit()


def _recover_id(db_factory, c: wk.Claim, client, snap: Snap, intent: PublishIntent) -> tuple[str | None, str | None]:
    """Live: Instagram's container status does not include the media id. The account's recent media is read, and an id
    is accepted only when exactly ONE post appeared in the window of our send, its caption is ours, and no other
    record claims it. Anything less certain leaves the id pending for a person."""
    if intent.send_started_at is None:
        return None, None
    lo, hi = intent.send_started_at - timedelta(seconds=30), intent.send_started_at + timedelta(minutes=10)
    try:
        found = client.recent_media(token=snap.token, account_id=snap.account, since=lo)
    except pub.PublishError:
        return None, None
    near = [m for m in found if m.timestamp is not None and lo <= m.timestamp <= hi]
    if len(near) != 1:
        return None, None
    with db_factory() as db:
        text_ = db.execute(select(PostRevision.composed_text).where(
            PostRevision.post_id == c.post_id, PostRevision.revision_no == intent.revision_no)).scalar_one() or ""
        taken = db.execute(select(func.count()).select_from(ScheduledPost).where(
            ScheduledPost.provider_media_id == near[0].media_id)).scalar_one()
        db.rollback()
    if taken or (near[0].caption or "").strip() != text_.strip():
        return None, None
    return near[0].media_id, near[0].permalink


def _withhold(db: Session, post: ScheduledPost, intent: PublishIntent, why: str, now) -> None:
    db.execute(update(PublishIntent).where(PublishIntent.id == intent.id, PublishIntent.status == "COMMITTED")
               .values(status="WITHHELD", resolved_at=now, outcome_code=why[:48], updated_at=func.now()))
    db.execute(update(PublishQuotaReservation).where(PublishQuotaReservation.post_id == post.id,
                                                     PublishQuotaReservation.status == "HELD")
               .values(status="RELEASED", resolved_at=now))
    _evidence(db, post.id, post.client_id, "SEND_WITHHELD", why, now, intent_id=intent.id,
              container_id=intent.container_id)
    core.move(db, post, "publish_unknown", event="publish.withheld", publish_stage="withheld_unsent",
              publish_reason=why[:48], details={"intent_id": str(intent.id), "reason": why, "sent": False})


def record_publish(db_factory, c: wk.Claim, intent_id: uuid.UUID, media_id: str | None, err, latency: int) -> str:
    s = get_settings()
    for attempt in (1, 2):
        try:
            with db_factory() as db:
                post = db.execute(select(ScheduledPost).where(ScheduledPost.id == c.post_id,
                                                              ScheduledPost.client_id == c.client_id)
                                  .with_for_update().execution_options(populate_existing=True)).scalar_one()
                intent = db.execute(select(PublishIntent).where(PublishIntent.id == intent_id).with_for_update()
                                    .execution_options(populate_existing=True)).scalar_one()
                now = clock.db_time(db)
                if media_id is not None and attempt == 1:
                    out = _confirm(db, post, intent, media_id, now, kind="PUBLISH_RESPONSE", latency=latency,
                                   action_id=c.action_id, fence=c.fence)
                    _finish(db, c, now, details={"outcome": "published"})
                    db.commit()
                    return out
                code = "media_id_conflict" if media_id is not None else err.code
                _evidence(db, post.id, post.client_id, "PUBLISH_RESPONSE", code, now, intent_id=intent.id,
                          container_id=intent.container_id, action_id=c.action_id, fence=c.fence, latency_ms=latency,
                          details={"category": err.category, "sent": err.sent} if err else {})
                if intent.status == "SENDING":
                    db.execute(update(PublishIntent).where(PublishIntent.id == intent.id, PublishIntent.status == "SENDING")
                               .values(status="UNCERTAIN", outcome_code=code[:48], updated_at=func.now()))
                    db.execute(update(PublishQuotaReservation).where(PublishQuotaReservation.post_id == post.id,
                                                                     PublishQuotaReservation.status == "HELD")
                               .values(status="UNCERTAIN"))
                if post.status == "PUBLISHING":
                    core.move(db, post, "publish_unknown", event="publish.outcome_unknown", publish_stage="uncertain",
                              publish_reason=code[:48], reconcile_budget=post.reconcile_reads + s.publish_reconcile_max_reads,
                              publish_next_at=now, details={"intent_id": str(intent.id), "code": code})
                _finish(db, c, now, code="publish_outcome_unknown", details={"outcome": "unknown"})
                db.commit()
                return "publish_outcome_unknown"
        except IntegrityError:
            continue      # e.g. the media id is already recorded for this destination: hold for review
    return "publish_outcome_unknown"


def _confirm(db: Session, post: ScheduledPost, intent: PublishIntent, media_id: str | None, now, *, kind: str,
             latency: int | None = None, action_id=None, fence=None) -> str:
    """Authoritative evidence for THIS intent's container: the provider says it is published."""
    sim = get_settings().publish_target == "simulated"
    ev = _evidence(db, post.id, post.client_id, kind, "published" if media_id else "published_id_unavailable", now,
                   intent_id=intent.id, container_id=intent.container_id, provider_status="PUBLISHED",
                   provider_media_id=media_id, authoritative=True, action_id=action_id, fence=fence, latency_ms=latency)
    if intent.status in ("SENDING", "UNCERTAIN", "CONFIRMED_ID_PENDING"):
        target = "CONFIRMED" if media_id else "CONFIRMED_ID_PENDING"
        if target != intent.status:
            db.execute(update(PublishIntent).where(PublishIntent.id == intent.id).values(
                status=target, provider_media_id=media_id, resolved_at=now, outcome_code="published",
                updated_at=func.now()))
    db.execute(update(PublishQuotaReservation).where(PublishQuotaReservation.post_id == post.id,
                                                     PublishQuotaReservation.status.in_(("HELD", "UNCERTAIN")))
               .values(status="CONSUMED", resolved_at=now))
    db.execute(update(PublishContainer).where(PublishContainer.id == intent.container_id).values(
        status="PUBLISHED", provider_status="PUBLISHED", last_read_at=now, updated_at=func.now()))
    common = {"publish_evidence_id": ev, "publish_reason": None, "publish_next_at": None,
              "publish_confirmed_at": func.coalesce(ScheduledPost.publish_confirmed_at, now)}
    if media_id:
        action = {"PUBLISHING": "publish_succeeded", "UNKNOWN_PUBLISH": "reconcile_published",
                  "PUBLISHED_ID_PENDING": "id_recovered"}.get(post.status)
        if action:
            core.move(db, post, action, event=f"publish.published{'_simulated' if sim else ''}", provider_media_id=media_id,
                      published_at=now, publish_stage="published", **common,
                      details={"intent_id": str(intent.id), "simulated": sim, "evidence_id": ev})
        return "published"
    action = {"PUBLISHING": "publish_confirmed_id_pending", "UNKNOWN_PUBLISH": "reconcile_id_pending"}.get(post.status)
    if action:
        core.move(db, post, action, event="publish.published_id_pending", publish_stage="id_pending", **common,
                  details={"intent_id": str(intent.id), "simulated": sim, "evidence_id": ev})
    return "published_id_pending"


# ------------------------------------------------------------------------------------------------ reconcile
def _reconcile(db_factory, c: wk.Claim, worker: str) -> str:
    s = get_settings()
    _parse(c)
    snap = _snap(db_factory, c)
    with db_factory() as db:
        intent = db.execute(select(PublishIntent).where(PublishIntent.post_id == c.post_id)).scalar_one_or_none()
        db.expunge_all()
        db.rollback()
    state, err, latency = None, None, None
    media_id, permalink = None, None
    if intent is not None:
        started = time.monotonic()
        try:
            state = _client().container_status(token=snap.token, container_id=intent.provider_container_id)
            media_id = state.media_id
            if state.status == "PUBLISHED" and media_id is None and snap.environment == "live":
                media_id, permalink = _recover_id(db_factory, c, _client(), snap, intent)
        except pub.PublishError as e:
            err = e
        latency = int((time.monotonic() - started) * 1000)
    with db_factory() as db:
        post = db.execute(select(ScheduledPost).where(ScheduledPost.id == c.post_id, ScheduledPost.client_id == c.client_id)
                          .with_for_update().execution_options(populate_existing=True)).scalar_one()
        action = db.execute(select(DispatchAction).where(DispatchAction.id == c.action_id).with_for_update()
                            .execution_options(populate_existing=True)).scalar_one()
        if action.status != "CLAIMED" or action.fence != c.fence:
            db.rollback()
            return "fenced_out"
        now = clock.db_time(db)
        reads = post.reconcile_reads + 1
        out = "inconclusive"
        if intent is None:
            out = "no_intent"
        else:
            intent = db.execute(select(PublishIntent).where(PublishIntent.id == intent.id).with_for_update()
                                .execution_options(populate_existing=True)).scalar_one()
            authority = intent.status in ("SENDING", "UNCERTAIN", "CONFIRMED_ID_PENDING")
            if state is not None and state.status == "PUBLISHED" and authority:
                out = _confirm(db, post, intent, media_id, now, kind="RECONCILE_READ", latency=latency,
                               action_id=c.action_id, fence=c.fence)
                if permalink:
                    _evidence(db, post.id, post.client_id, "STATUS_READ", "permalink", now, provider_media_id=media_id,
                              details={"permalink": permalink})
            else:
                code = (f"read_{state.status.lower()}" if state else f"read_failed_{err.code}") if intent else "no_intent"
                if state is not None and state.status == "PUBLISHED":
                    code = "published_without_send_authority"
                _evidence(db, post.id, post.client_id, "RECONCILE_READ", code, now, intent_id=intent.id,
                          container_id=intent.container_id, provider_status=state.status if state else None,
                          action_id=c.action_id, fence=c.fence, latency_ms=latency)
                out = f"inconclusive:{code}"
        post = db.execute(select(ScheduledPost).where(ScheduledPost.id == c.post_id)
                          .execution_options(populate_existing=True)).scalar_one()
        held = post.status in HELD
        more = held and reads < post.reconcile_budget
        db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id).values(
            reconcile_reads=reads,
            publish_next_at=now + timedelta(seconds=s.publish_reconcile_interval_seconds) if more else None,
            **({"publish_stage": "held_reconcile_exhausted"} if held and not more else {}),
            updated_at=func.now()))
        _finish(db, c, now, details={"outcome": out[:48], "read": reads})
        db.commit()
    return out


# ------------------------------------------------------------------------------------------------ watchdog
def sender_lost(db: Session, post: ScheduledPost, a: DispatchAction) -> str:
    """The claim holding the send authority expired (worker killed/paused). Caller holds post -> action locks.
    COMMITTED (never sent) -> ABANDONED; SENDING (may have been sent) -> UNCERTAIN. Never re-armed."""
    s = get_settings()
    intent = db.execute(select(PublishIntent).where(PublishIntent.post_id == post.id).with_for_update()
                        .execution_options(populate_existing=True)).scalar_one_or_none()
    now = clock.db_time(db)
    db.execute(update(DispatchAction).where(DispatchAction.id == a.id).values(
        status="FAILED", last_error_code="sender_lost", lease_owner=None, lease_expires_at=None, updated_at=func.now()))
    if intent is None or post.status != "PUBLISHING":
        return "sender_lost_no_change"
    if intent.status == "COMMITTED":
        db.execute(update(PublishIntent).where(PublishIntent.id == intent.id, PublishIntent.status == "COMMITTED")
                   .values(status="ABANDONED", resolved_at=now, outcome_code="sender_lost_before_send",
                           updated_at=func.now()))
        db.execute(update(PublishQuotaReservation).where(PublishQuotaReservation.post_id == post.id,
                                                         PublishQuotaReservation.status == "HELD")
                   .values(status="RELEASED", resolved_at=now))
        _evidence(db, post.id, post.client_id, "SENDER_LOST", "abandoned_unsent", now, intent_id=intent.id,
                  container_id=intent.container_id, action_id=a.id, fence=a.fence)
        core.move(db, post, "publish_unknown", event="publish.sender_lost", publish_stage="abandoned_unsent",
                  publish_reason="sender_lost_before_send", details={"intent_id": str(intent.id), "sent": False})
        return "abandoned_unsent"
    if intent.status == "SENDING":
        db.execute(update(PublishIntent).where(PublishIntent.id == intent.id, PublishIntent.status == "SENDING")
                   .values(status="UNCERTAIN", outcome_code="sender_lost_after_send_start", updated_at=func.now()))
        db.execute(update(PublishQuotaReservation).where(PublishQuotaReservation.post_id == post.id,
                                                         PublishQuotaReservation.status == "HELD")
                   .values(status="UNCERTAIN"))
        _evidence(db, post.id, post.client_id, "SENDER_LOST", "sender_lost_after_send_start", now,
                  intent_id=intent.id, container_id=intent.container_id, action_id=a.id, fence=a.fence)
        core.move(db, post, "publish_unknown", event="publish.sender_lost", publish_stage="sender_lost",
                  publish_reason="sender_lost_after_send_start",
                  reconcile_budget=post.reconcile_reads + s.publish_reconcile_max_reads, publish_next_at=now,
                  details={"intent_id": str(intent.id), "sent": "maybe"})
        return "uncertain"
    return "sender_lost_no_change"


# ------------------------------------------------------------------------------------------------ entry
HANDLERS = {"CREATE_CONTAINER": _create, "POLL_CONTAINER": _poll, "PUBLISH": _publish, "RECONCILE": _reconcile}


def run(db_factory, c: wk.Claim, worker: str) -> str:
    handler = HANDLERS.get(c.step)
    if handler is None:   # unreachable: claim refuses unknown steps; fail closed anyway
        return wk.fail(db_factory, c, "unsupported_step", permanent=True)
    try:
        return handler(db_factory, c, worker)
    except (wk.Recoverable, faults.InjectedRecoverable) as e:
        return wk.fail(db_factory, c, getattr(e, "code", "recoverable"), permanent=False)
    except (wk.Permanent, faults.InjectedPermanent) as e:
        return wk.fail(db_factory, c, getattr(e, "code", "permanent"), permanent=True)


# ------------------------------------------------------------------------------------------------ user
def request_reconcile(db: Session, post: ScheduledPost, actor_user_id: uuid.UUID, note: str | None) -> dict:
    """Operator request: schedule a bounded budget of READ-ONLY provider reads and record a review note.
    It cannot change the post's outcome, publish, re-send or mark anything published or failed."""
    s = get_settings()
    now = clock.db_time(db)
    budget = min(32000, post.reconcile_reads + s.publish_reconcile_max_reads)
    _evidence(db, post.id, post.client_id, "REVIEW_NOTE", "reconcile_requested", now, actor_user_id=actor_user_id,
              details={"note_chars": len(note or ""), "reads_scheduled": budget - post.reconcile_reads})
    _set(db, post, reconcile_budget=budget, publish_next_at=now, publish_stage="reconcile_requested")
    return {"reads_scheduled": budget - post.reconcile_reads, "status": post.status}
