from __future__ import annotations

import uuid
from datetime import UTC

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from ..auth import ClientContext
from ..dispatch.core import supersede_open_actions
from ..domain.permissions import ALL_ACTIONS, role_allows
from ..domain.states import (
    DISPATCH_HELD_STATUSES,
    EDITABLE_STATUSES,
    SCHEDULED_EDIT_STATUSES,
    TRANSITIONS,
    PostStatus,
    find_transition,
    transitions_from,
    user_actions_from,
)
from ..errors import AppError, ErrorCode, FieldError, not_found
from ..media import attach
from ..media.profiles import PROFILE_VERSION
from ..media.uploads import lock_client
from ..models import InstagramConnection, PostMediaItem, PostRevision, PublishAuditLog, ScheduledPost, UploadAsset
from ..scheduling import timeresolve
from ..schemas import DestinationOut, DraftOut, ScheduleViewOut
from ..settings import get_settings
from .connections import live_connection


def allowed_actions(ctx: ClientContext, status: str) -> list[str]:
    """User actions legal from ``status`` AND permitted for this caller and client policy (UI hint only;
    the server re-checks everything on submit)."""
    out = []
    for t in transitions_from(PostStatus(status)):
        if t.actor != "user" or not role_allows(ctx.role, t.permission or ""):
            continue
        if t.action == "schedule" and ctx.client.requires_approval:
            continue
        out.append(t.action)
    return out


def _schedule_view(rev: PostRevision, display_tz: str | None) -> ScheduleViewOut | None:
    if rev.scheduled_at is None or rev.tz_name is None or rev.local_wall_time is None:
        return None
    wall = rev.local_wall_time
    view = ScheduleViewOut(local_date=wall.date().isoformat(), local_time=wall.strftime("%H:%M"), timezone=rev.tz_name,
                           utc_offset=timeresolve.format_offset(rev.utc_offset_minutes or 0),
                           utc=rev.scheduled_at.astimezone(UTC).isoformat().replace("+00:00", "Z"))
    if display_tz:
        try:
            view.display = timeresolve.local_view(rev.scheduled_at, display_tz)
        except timeresolve.TimeProblem:
            view.display = None
    return view


def _destination(db: Session, post: ScheduledPost) -> DestinationOut | None:
    if post.target_connection_id is None or post.target_account_id is None:
        return None
    conn = db.execute(select(InstagramConnection).where(
        InstagramConnection.id == post.target_connection_id,
        InstagramConnection.client_id == post.client_id)).scalar_one_or_none()
    current = bool(conn and conn.status == "ACTIVE" and conn.generation == post.target_connection_generation
                   and conn.provider_account_id == post.target_account_id)
    return DestinationOut(connection_id=post.target_connection_id, environment=post.target_environment or "",
                          account_id=post.target_account_id,
                          connection_generation=post.target_connection_generation or 0,
                          handle=conn.display_username if conn else None, current=current)


def render(db: Session, ctx: ClientContext, post: ScheduledPost, rev: PostRevision,
           display_tz: str | None = None) -> DraftOut:
    out = to_out(post, rev, ctx, attach.items_for_revision(db, ctx.client.id, rev.id))
    out.schedule = _schedule_view(rev, display_tz or ctx.client.timezone)
    out.destination = _destination(db, post)
    from ..dispatch import view as dispatch_view
    out.dispatch = dispatch_view.build(db, post, ctx.role)
    return out


def to_out(post: ScheduledPost, rev: PostRevision, ctx: ClientContext,
           items: list[tuple[int, UploadAsset]] | None = None) -> DraftOut:
    items = items or []
    return DraftOut(
        generation=post.generation,
        scheduled_revision=post.scheduled_revision_no,
        approved_generation=post.approved_generation,
        external_id=post.external_id,
        id=post.id,
        client_id=post.client_id,
        status=post.status,
        caption=rev.composed_text,
        revision=post.current_revision_no,
        version=post.version,
        approved_revision=post.approved_revision_no,
        target_connection_id=post.target_connection_id,
        scheduled_at=post.scheduled_at,
        allowed_actions=allowed_actions(ctx, post.status),
        created_at=post.created_at,
        updated_at=post.updated_at,
        format=rev.format,
        media=attach.media_out(items),
        media_check=attach.evaluate(rev.format, items),
        audio=rev.audio,
        simulation_only=not get_settings().live_publishing_enabled,
    )


def _out(db: Session, post: ScheduledPost, rev: PostRevision, ctx: ClientContext) -> DraftOut:
    return render(db, ctx, post, rev)


def _insert_items(db: Session, ctx: ClientContext, rev: PostRevision, asset_ids: list[uuid.UUID]) -> None:
    for pos, aid in enumerate(asset_ids, start=1):
        db.execute(insert(PostMediaItem).values(client_id=ctx.client.id, revision_id=rev.id, asset_id=aid,
                                                position=pos))


def audit(
    db: Session,
    ctx: ClientContext,
    *,
    event_type: str,
    post: ScheduledPost | None = None,
    from_status: str | None = None,
    to_status: str | None = None,
    revision_no: int | None = None,
    request_id: str | None = None,
    details: dict | None = None,
) -> None:
    db.execute(
        insert(PublishAuditLog).values(
            client_id=ctx.client.id,
            post_id=post.id if post else None,
            actor_type="USER",
            actor_user_id=ctx.user.id,
            event_type=event_type,
            from_status=from_status,
            to_status=to_status,
            revision_no=revision_no,
            request_id=request_id,
            details=details or {},
        )
    )


def _load(db: Session, ctx: ClientContext, post_id: uuid.UUID) -> tuple[ScheduledPost, PostRevision]:
    # The tenant filter is explicit on every query: an ID from another client simply does not match.
    row = db.execute(
        select(ScheduledPost, PostRevision)
        .join(
            PostRevision,
            (PostRevision.post_id == ScheduledPost.id)
            & (PostRevision.client_id == ScheduledPost.client_id)
            & (PostRevision.revision_no == ScheduledPost.current_revision_no),
        )
        .where(ScheduledPost.id == post_id, ScheduledPost.client_id == ctx.client.id)
    ).first()
    if row is None:
        raise not_found("Draft")
    return row[0], row[1]


def get_draft(db: Session, ctx: ClientContext, post_id: uuid.UUID) -> DraftOut:
    ctx.require("post.read")
    return _out(db, *_load(db, ctx, post_id), ctx)


def list_drafts(
    db: Session, ctx: ClientContext, *, status: str | None, limit: int, offset: int
) -> list[DraftOut]:
    ctx.require("post.read")
    q = (
        select(ScheduledPost, PostRevision)
        .join(
            PostRevision,
            (PostRevision.post_id == ScheduledPost.id)
            & (PostRevision.client_id == ScheduledPost.client_id)
            & (PostRevision.revision_no == ScheduledPost.current_revision_no),
        )
        .where(ScheduledPost.client_id == ctx.client.id)
        .order_by(ScheduledPost.created_at.desc(), ScheduledPost.id)
        .limit(limit)
        .offset(offset)
    )
    if status:
        q = q.where(ScheduledPost.status == status)
    return [_out(db, p, r, ctx) for p, r in db.execute(q).all()]


def create_draft(db: Session, ctx: ClientContext, caption: str, request_id: str | None,
                 fmt: str | None = None, media: list[uuid.UUID] | None = None) -> DraftOut:
    ctx.require("post.create")
    media = list(media or [])
    if media or fmt:
        lock_client(db, ctx.client.id)  # serialized against cleanup's purge decisions (T3-18)
        attach.resolve(db, ctx.client.id, fmt, media)  # raises before anything is written
    post = db.execute(
        insert(ScheduledPost)
        .values(client_id=ctx.client.id, status="DRAFT", created_by_user_id=ctx.user.id, format=fmt)
        .returning(ScheduledPost)
    ).scalar_one()
    rev = db.execute(
        insert(PostRevision)
        .values(
            client_id=ctx.client.id,
            post_id=post.id,
            revision_no=1,
            composed_text=caption,
            format=fmt,
            created_by_user_id=ctx.user.id,
        )
        .returning(PostRevision)
    ).scalar_one()
    _insert_items(db, ctx, rev, media)
    audit(db, ctx, event_type="post.created", post=post, to_status="DRAFT", revision_no=1,
          request_id=request_id, details={"format": fmt, "media_count": len(media)} if media or fmt else None)
    return _out(db, post, rev, ctx)


def update_draft(
    db: Session,
    ctx: ClientContext,
    post_id: uuid.UUID,
    caption: str,
    expected_revision: int,
    request_id: str | None,
    *,
    fmt: str | None = None,
    fmt_given: bool = False,
    media: list[uuid.UUID] | None = None,
    audio: dict | None = None,
    audio_given: bool = False,
) -> DraftOut:
    ctx.require("post.update")
    # Before the revision check, so purge, attach, scheduling and imports serialize per client.
    lock_client(db, ctx.client.id)
    # One atomic statement is the optimistic check: it only matches if nobody moved the revision.
    post = db.execute(
        update(ScheduledPost)
        .where(
            ScheduledPost.id == post_id,
            ScheduledPost.client_id == ctx.client.id,
            ScheduledPost.status.in_([s.value for s in EDITABLE_STATUSES]),
            ScheduledPost.current_revision_no == expected_revision,
        )
        .values(
            current_revision_no=expected_revision + 1,
            version=ScheduledPost.version + 1,
            updated_at=func.now(),
        )
        .returning(ScheduledPost)
    ).scalar_one_or_none()
    if post is None:
        current = db.execute(
            select(ScheduledPost).where(
                ScheduledPost.id == post_id, ScheduledPost.client_id == ctx.client.id
            )
        ).scalar_one_or_none()
        if current is None:
            raise not_found("Draft")
        refuse_if_publish_barrier(current)
        if current.status not in {s.value for s in EDITABLE_STATUSES}:
            raise AppError(
                409,
                ErrorCode.INVALID_TRANSITION,
                f"A post in status {current.status} cannot be edited.",
                details={"status": current.status},
            )
        raise AppError(
            409,
            ErrorCode.REVISION_CONFLICT,
            "This draft was changed elsewhere. Reload to see the latest revision.",
            fields=[FieldError(path="body.expected_revision", code="stale", message="Stale revision.")],
            details={"current_revision": current.current_revision_no},
        )
    prev = db.execute(
        select(PostRevision).where(
            PostRevision.post_id == post.id,
            PostRevision.client_id == ctx.client.id,
            PostRevision.revision_no == expected_revision,
        )
    ).scalar_one()
    from_status = post.status
    new_format = fmt if fmt_given else prev.format
    if media is None:
        new_media = [a.id for _, a in attach.items_for_revision(db, ctx.client.id, prev.id)]
    else:
        new_media = list(media)
    if fmt_given or media is not None:
        assets = attach.resolve(db, ctx.client.id, new_format, new_media)  # re-evaluates EVERY attachment
    else:
        assets = [a for _, a in attach.items_for_revision(db, ctx.client.id, prev.id)]
    new_audio = _next_audio(db, ctx, post.id, prev.audio, audio, audio_given, new_format, [a.id for a in assets])
    status_values: dict = {}
    to_status = post.status
    if post.status in {s.value for s in SCHEDULED_EDIT_STATUSES}:
        to_status, status_values = _revalidate_scheduled_edit(db, ctx, post, prev, caption, new_format, assets,
                                                               new_audio)
    if status_values:
        # The old generation's queued/claimed work can never complete now; close it in this transaction.
        supersede_open_actions(db, post.id, ctx.client.id, "post_edited")
    if new_format != post.format or status_values:
        post = db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id,
                                                      ScheduledPost.client_id == ctx.client.id)
                          .values(format=new_format, **status_values).returning(ScheduledPost)).scalar_one()
    rev = db.execute(
        insert(PostRevision)
        .values(
            client_id=ctx.client.id,
            post_id=post.id,
            revision_no=expected_revision + 1,
            composed_text=caption,
            format=new_format,
            target_connection_id=prev.target_connection_id,
            target_environment=prev.target_environment,
            target_account_id=prev.target_account_id,
            target_connection_generation=prev.target_connection_generation,
            scheduled_at=prev.scheduled_at,
            tz_name=prev.tz_name,
            local_wall_time=prev.local_wall_time,
            utc_offset_minutes=prev.utc_offset_minutes,
            profile_version=PROFILE_VERSION,
            audio=new_audio,
            created_by_user_id=ctx.user.id,
        )
        .returning(PostRevision)
    ).scalar_one()
    _insert_items(db, ctx, rev, new_media)
    details = {"format": new_format, "media_count": len(new_media)} if (fmt_given or media is not None) else {}
    if status_values:
        details |= {"approval_reset": True, "schedule_generation": post.generation}
    audit(db, ctx, event_type="post.revised", post=post, from_status=from_status,
          to_status=to_status, revision_no=rev.revision_no, request_id=request_id, details=details or None)
    return _out(db, post, rev, ctx)


def _next_audio(db: Session, ctx: ClientContext, post_id: uuid.UUID, current: dict | None, choice: dict | None,
                given: bool, fmt: str | None, asset_ids: list[uuid.UUID]) -> dict | None:
    """The audio of the new revision. An explicit choice is validated. Otherwise the current one is kept while it still
    fits the media and format; when the media changed, the post goes back to the sound of its own media."""
    from .audio import audio_problems, resolve_choice
    if not given and current is None:
        return None
    conn = live_connection(db, ctx.client.id)
    if given:
        return resolve_choice(db, ctx, post_id, choice, fmt, asset_ids, conn)
    if current and current.get("mode") == "instagram":
        # Kept even while it is unavailable: scheduling refuses it with the reason instead of dropping it silently.
        return current if fmt == "REEL" else None
    return None if audio_problems(db, client_id=ctx.client.id, post_id=post_id, audio=current, fmt=fmt,
                                  asset_ids=asset_ids, conn=conn, check_open=False) else current


def _revalidate_scheduled_edit(db: Session, ctx: ClientContext, post: ScheduledPost, prev: PostRevision,
                               caption: str, fmt: str | None, assets: list[UploadAsset],
                               audio: dict | None = None) -> tuple[str, dict]:
    """An edit to a saved schedule must still be schedulable to the SAME destination identity and
    generation. It gets a new schedule generation and loses any approval; review-required clients go
    back to AWAITING_APPROVAL. Raises (nothing written) when the edited post would not be valid."""
    from ..scheduling import clock
    from ..scheduling.service import audio_state, full_problems, problems_error

    conn = live_connection(db, ctx.client.id, for_update=True)
    if conn is None or conn.id != post.target_connection_id or conn.provider_account_id != post.target_account_id \
            or conn.generation != post.target_connection_generation:
        raise AppError(409, ErrorCode.TARGET_CHANGED, "The destination account changed or was disconnected since "
                       "this post was scheduled. Reschedule it to confirm the destination before editing.")
    problems = [p for p in full_problems(conn=conn, fmt=fmt, caption=caption, assets=assets, utc=prev.scheduled_at,
                                         now=clock.db_now(db),
                                         audio=audio_state(db, ctx, post, audio, fmt, assets, conn)) if p.severity == "error"]
    if problems:
        raise problems_error(problems, "This change would make the scheduled post invalid. Nothing was changed.")
    # Work already held by the dispatcher (queued, preparing, prepared, retry wait) starts over from PENDING:
    # the old preparation was for another revision and is superseded.
    if ctx.client.requires_approval:
        to_status = "AWAITING_APPROVAL"
    elif post.status in {s.value for s in DISPATCH_HELD_STATUSES}:
        to_status = "PENDING"
    else:
        to_status = post.status
    return to_status, dict(dispatch_reason=None, prepared_at=None, resume_step=None,
        status=to_status, generation=post.generation + 1, scheduled_revision_no=post.current_revision_no,
        approved_revision_no=None, approved_generation=None, approved_by_user_id=None, approved_at=None,
        next_action="ENQUEUE" if to_status == "PENDING" else None,
        next_action_at=post.scheduled_at if to_status == "PENDING" else None)


def _revalidate_reentry(db: Session, ctx: ClientContext, post: ScheduledPost, rev: PostRevision) -> dict:
    """A draft that already carries a reviewed time and destination (e.g. after unschedule) re-enters a
    schedule only if the SAME destination identity and generation are still connected and everything
    else still validates against database time. A different destination needs the schedule endpoint."""
    from ..scheduling import clock
    from ..scheduling.service import _current_assets, audio_state, full_problems, problems_error

    conn = live_connection(db, ctx.client.id, for_update=True)
    if conn is None or conn.id != rev.target_connection_id or conn.provider_account_id != rev.target_account_id \
            or conn.generation != rev.target_connection_generation:
        raise AppError(409, ErrorCode.TARGET_CHANGED, "The destination account changed or was disconnected. "
                       "Schedule the post again to review the destination.")
    assets = _current_assets(db, ctx, rev)
    problems = [p for p in full_problems(conn=conn, fmt=rev.format, caption=rev.composed_text, assets=assets,
                                         utc=rev.scheduled_at, now=clock.db_now(db),
                                         audio=audio_state(db, ctx, post, rev.audio, rev.format, assets, conn)) if p.severity == "error"]
    if problems:
        raise problems_error(problems, "This post is not ready to be scheduled. Nothing was changed.")
    return dict(scheduled_revision_no=rev.revision_no, scheduled_at=rev.scheduled_at, format=rev.format,
                target_connection_id=conn.id, target_environment=conn.environment,
                target_account_id=conn.provider_account_id, target_connection_generation=conn.generation)


_ACTION_PERMISSION: dict[str, str] = {}
for _t in TRANSITIONS:
    if _t.actor == "user" and _t.permission:
        _ACTION_PERMISSION.setdefault(_t.action, _t.permission)
assert set(_ACTION_PERMISSION.values()) <= ALL_ACTIONS


def schedulability_problems(post: ScheduledPost, rev: PostRevision, media_count: int) -> list[FieldError]:
    """Why this post cannot enter scheduled work yet. Real validation arrives with later phases."""
    problems: list[FieldError] = []
    if rev.target_connection_id is None:
        problems.append(FieldError(path="target_connection_id", code="instagram_identity_required",
                                   message="Choose a connected Instagram account."))
    if media_count == 0:
        problems.append(FieldError(path="media", code="media_required",
                                   message="Attach at least one media asset."))
    if rev.scheduled_at is None:
        problems.append(FieldError(path="scheduled_at", code="schedule_time_required",
                                   message="Choose a publish date and time."))
    return problems


def authorize_action(ctx: ClientContext, action: str) -> None:
    needed = _ACTION_PERMISSION.get(action)
    if needed is None:
        raise AppError(
            422, ErrorCode.VALIDATION_FAILED, "Unknown or system-only action.",
            fields=[FieldError(path="body.action", code="unknown_action", message="Unknown action.")],
        )
    ctx.require(needed)  # permission first, so state is never revealed to an unauthorized caller


def reconcile(db: Session, ctx: ClientContext, post_id: uuid.UUID, *, expected_version: int, note: str | None,
              request_id: str | None) -> DraftOut:
    """Prompt 6: request READ-ONLY reconciliation of a held post (UNKNOWN_PUBLISH / PUBLISHED_ID_PENDING).
    Schedules a bounded number of provider reads of the exact container named by the post's intent and
    records a review note. It cannot publish, re-send, or assert any outcome: only provider evidence moves
    the post."""
    ctx.require("post.reconcile")
    from ..dispatch import publisher
    _load(db, ctx, post_id)  # 404 policy first (another client's post looks missing)
    post = db.execute(select(ScheduledPost).where(ScheduledPost.id == post_id, ScheduledPost.client_id == ctx.client.id)
                      .with_for_update().execution_options(populate_existing=True)).scalar_one()
    if post.status not in ("UNKNOWN_PUBLISH", "PUBLISHED_ID_PENDING"):
        raise AppError(409, ErrorCode.INVALID_TRANSITION,
                       f"Reconciliation is only for posts held after a publish attempt (this one is {post.status}).",
                       details={"status": post.status})
    if post.version != expected_version:
        raise AppError(409, ErrorCode.VERSION_CONFLICT, "This post was changed elsewhere. Reload and try again.",
                       details={"current_version": post.version})
    publisher.request_reconcile(db, post, ctx.user.id, note)
    audit(db, ctx, post=post, event_type="post.reconcile_requested", from_status=post.status,
          to_status=post.status, revision_no=post.current_revision_no, request_id=request_id,
          details={"note_chars": len(note or "")})
    db.commit()
    return _out(db, *_load(db, ctx, post_id), ctx)


def refuse_if_publish_barrier(post: ScheduledPost) -> None:
    """Prompt 6 logical-post barrier (every user mutation path): once a final publish intent is committed,
    nothing may edit, reschedule, cancel, approve, resubmit or reopen the post. A DB trigger enforces it too."""
    if post.publish_barrier_at is not None:
        at = post.publish_barrier_at.isoformat()
        raise AppError(409, ErrorCode.PUBLISH_IN_FLIGHT,
                       f"A final publish intent was committed for this post at {at}. It can "
                       "no longer be edited, rescheduled, cancelled or resubmitted; only read-only reconciliation "
                       "is possible.", details={"status": post.status, "intent_committed_at": at})


def transition(
    db: Session,
    ctx: ClientContext,
    post_id: uuid.UUID,
    *,
    action: str,
    expected_version: int,
    revision_no: int | None,
    request_id: str | None,
) -> DraftOut:
    authorize_action(ctx, action)
    if action == "approve":
        # One approval path (rechecks destination, media and time against DB time under locks).
        from ..scheduling import service as scheduling
        _load(db, ctx, post_id)  # 404 policy first
        return scheduling.approve(db, ctx, post_id, expected_version=expected_version, revision_no=revision_no,
                                  request_id=request_id)
    lock_client(db, ctx.client.id)  # same lock order as scheduling and imports
    post, rev = _load(db, ctx, post_id)
    # Canonical order post -> connection -> actions (the dispatcher uses the same suffix).
    post = db.execute(select(ScheduledPost).where(ScheduledPost.id == post.id, ScheduledPost.client_id == ctx.client.id)
                      .with_for_update().execution_options(populate_existing=True)).scalar_one()
    refuse_if_publish_barrier(post)
    t = find_transition(PostStatus(post.status), action)
    if t is None or t.actor != "user":
        raise AppError(
            409, ErrorCode.INVALID_TRANSITION,
            f"Action '{action}' is not allowed while the post is {post.status}.",
            details={"status": post.status, "allowed_actions": list(user_actions_from(PostStatus(post.status)))},
        )
    if post.version != expected_version:
        raise AppError(409, ErrorCode.VERSION_CONFLICT,
                       "This post was changed elsewhere. Reload and try again.",
                       details={"current_version": post.version})
    if action == "schedule" and ctx.client.requires_approval:
        raise AppError(409, ErrorCode.INVALID_TRANSITION,
                       "This client requires approval; use request_approval.",
                       details={"status": post.status})
    if t.target == PostStatus.PENDING and t.source != PostStatus.DRAFT and ctx.client.requires_approval:
        raise AppError(409, ErrorCode.INVALID_TRANSITION,
                       "This client requires approval: reschedule the post to send it for review again.",
                       details={"status": post.status, "requires_approval": True})
    if t.leaves_draft:
        media_count = db.execute(
            select(func.count()).select_from(PostMediaItem).where(
                PostMediaItem.revision_id == rev.id, PostMediaItem.client_id == ctx.client.id
            )
        ).scalar_one()
        problems = schedulability_problems(post, rev, media_count)
        if problems:
            raise AppError(422, ErrorCode.NOT_SCHEDULABLE,
                           "This post is not ready to be scheduled.", fields=problems)
        schedule_values = _revalidate_reentry(db, ctx, post, rev)
    else:
        schedule_values = {}

    # Every user transition starts a new schedule generation and drops any approval: a task, receipt or
    # approval minted before it can never qualify afterwards. Cancel keeps history and external_id.
    values: dict = dict(status=t.target.value, version=ScheduledPost.version + 1, updated_at=func.now(),
                        generation=ScheduledPost.generation + 1, approved_revision_no=None,
                        approved_generation=None, approved_by_user_id=None, approved_at=None,
                        **schedule_values)
    if t.target == PostStatus.CANCELLED:
        values["cancelled_at"] = func.now()
    if t.target == PostStatus.PENDING:
        values.update(next_action="ENQUEUE", next_action_at=post.scheduled_at)
    if t.target in (PostStatus.DRAFT, PostStatus.AWAITING_APPROVAL) or t.target == PostStatus.CANCELLED:
        values.update(next_action=None, next_action_at=None)
    values.update(dispatch_reason=None, resume_step=None)
    if t.target != PostStatus.CANCELLED:
        values.update(prepared_at=None)

    updated = db.execute(
        update(ScheduledPost)
        .where(
            ScheduledPost.id == post.id,
            ScheduledPost.client_id == ctx.client.id,
            ScheduledPost.status == post.status,
            ScheduledPost.version == expected_version,
        )
        .values(**values)
        .returning(ScheduledPost)
    ).scalar_one_or_none()
    if updated is None:
        raise AppError(409, ErrorCode.VERSION_CONFLICT,
                       "This post was changed elsewhere. Reload and try again.")
    superseded = supersede_open_actions(db, updated.id, ctx.client.id, f"user_{action}")
    audit(db, ctx, event_type=f"post.{action}", post=updated, from_status=post.status,
          to_status=updated.status, revision_no=updated.current_revision_no, request_id=request_id,
          details={"dispatch_actions_superseded": superseded} if superseded else None)
    return _out(db, updated, rev, ctx)
