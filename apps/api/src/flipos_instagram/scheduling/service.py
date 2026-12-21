"""Single-post scheduling: schedule, submit for approval, approve, reschedule and the month listing.

Every write follows the same order: permission -> load the post (client-scoped) -> optimistic version
check -> client media lock -> destination row lock -> asset share locks -> DATABASE time -> shared
validation -> one new immutable revision + one conditional post update + audit. Any problem raises
before anything is written. Nothing here sends, queues or publishes: PENDING means a saved schedule.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from ..auth import ClientContext
from ..domain.states import RESCHEDULABLE_STATUSES
from ..errors import AppError, ErrorCode, FieldError, not_found
from ..media import attach
from ..media.profiles import PROFILE_VERSION
from ..media.uploads import lock_client
from ..models import InstagramConnection, PostMediaItem, PostRevision, ScheduledPost, UploadAsset
from ..schemas import DraftOut, ScheduleIn, ScheduleListOut
from ..services.connections import live_connection
from . import clock, timeresolve, validate
from .timeresolve import Resolved, TimeProblem
from .validate import Problem


def problems_error(problems: list[Problem], message: str, code: ErrorCode = ErrorCode.NOT_SCHEDULABLE,
                   status: int = 422, prefix: str = "body") -> AppError:
    return AppError(status, code, message,
                    fields=[FieldError(path=f"{prefix}.{p.field}", code=p.code, message=f"{p.message} {p.fix}")
                            for p in problems],
                    details={"problems": [p.as_dict() for p in problems]})


def resolve_when(when) -> Resolved:
    try:
        return timeresolve.resolve(when.local_date, when.local_time, when.timezone, when.utc_offset)
    except TimeProblem as e:
        raise problems_error([Problem(e.code, f"when.{e.field}", e.message, e.fix)],
                             "The schedule time cannot be used. Nothing was changed.") from None


def _lock_post(db: Session, ctx: ClientContext, post_id: uuid.UUID) -> tuple[ScheduledPost, PostRevision]:
    row = db.execute(
        select(ScheduledPost).where(ScheduledPost.id == post_id, ScheduledPost.client_id == ctx.client.id)
        .with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise not_found("Draft")
    from ..services.drafts import refuse_if_publish_barrier
    refuse_if_publish_barrier(row)   # Prompt 6: schedule, reschedule and approve all pass through here
    rev = db.execute(select(PostRevision).where(
        PostRevision.post_id == row.id, PostRevision.client_id == ctx.client.id,
        PostRevision.revision_no == row.current_revision_no)).scalar_one()
    return row, rev


def _check_version(post: ScheduledPost, expected: int) -> None:
    if post.version != expected:
        raise AppError(409, ErrorCode.VERSION_CONFLICT, "This post was changed elsewhere. Reload and try again.",
                       details={"current_version": post.version})


def _current_assets(db: Session, ctx: ClientContext, rev: PostRevision) -> list[UploadAsset]:
    ids = [a.id for _, a in attach.items_for_revision(db, ctx.client.id, rev.id)]
    if not ids:
        return []
    rows = {a.id: a for a in db.execute(select(UploadAsset).where(
        UploadAsset.id.in_(ids), UploadAsset.client_id == ctx.client.id).with_for_update(read=True)).scalars()}
    return [rows[i] for i in ids]


def lock_destination(db: Session, ctx: ClientContext) -> InstagramConnection | None:
    return live_connection(db, ctx.client.id, for_update=True)


def confirm_destination(conn: InstagramConnection | None, dest, fmt: str | None) -> InstagramConnection:
    problems = validate.target_problems(conn, fmt)
    if problems:
        raise problems_error(problems, "This post cannot be scheduled to that destination. Nothing was changed.")
    assert conn is not None
    if dest.connection_id != conn.id or dest.connection_generation != conn.generation:
        raise AppError(409, ErrorCode.TARGET_CHANGED,
                       "The connected account changed since you reviewed it. Review the destination again.",
                       details={"connection_id": str(conn.id), "connection_generation": conn.generation,
                                "handle": conn.display_username})
    return conn


def full_problems(*, conn: InstagramConnection | None, fmt: str | None, caption: str, assets: list[UploadAsset],
                  utc: datetime | None, now: datetime, audio: list[Problem] | None = None) -> list[Problem]:
    """Everything a saved schedule must satisfy, in one place (also used on approval and by imports).
    ``audio``: the result of ``audio_state`` for the revision."""
    out = list(audio or []) + validate.target_problems(conn, fmt) + validate.caption_problems(caption) + validate.media_problems(fmt, assets)
    if utc is None:
        out.append(Problem("schedule_time_required", "when", "Choose a publish date and time.", "Pick a time."))
    else:
        out += validate.time_problems(utc, now)
    return out


def audio_state(db: Session, ctx: ClientContext, post: ScheduledPost, audio: dict | None, fmt: str | None,
                assets: list[UploadAsset], conn: InstagramConnection | None) -> list[Problem]:
    from ..services.audio import audio_problems
    return audio_problems(db, client_id=ctx.client.id, post_id=post.id, audio=audio, fmt=fmt,
                          asset_ids=[a.id for a in assets], conn=conn)


def new_revision(db: Session, ctx: ClientContext, post: ScheduledPost, *, caption: str, fmt: str | None,
                 asset_ids: list[uuid.UUID], when: Resolved | None, conn: InstagramConnection | None,
                 from_rev: PostRevision | None = None, audio: dict | None = None) -> PostRevision:
    """Insert revision current+1 (immutable). ``when``/``conn`` None = carry the previous values."""
    sched = dict(scheduled_at=when.utc, tz_name=when.tz_name, local_wall_time=when.wall,
                 utc_offset_minutes=when.offset_minutes) if when else dict(
        scheduled_at=from_rev.scheduled_at, tz_name=from_rev.tz_name, local_wall_time=from_rev.local_wall_time,
        utc_offset_minutes=from_rev.utc_offset_minutes) if from_rev else {}
    target = dict(target_connection_id=conn.id, target_environment=conn.environment,
                  target_account_id=conn.provider_account_id, target_connection_generation=conn.generation) if conn \
        else dict(target_connection_id=from_rev.target_connection_id, target_environment=from_rev.target_environment,
                  target_account_id=from_rev.target_account_id,
                  target_connection_generation=from_rev.target_connection_generation) if from_rev else {}
    rev = db.execute(insert(PostRevision).values(
        client_id=ctx.client.id, post_id=post.id, revision_no=post.current_revision_no + 1, composed_text=caption,
        format=fmt, created_by_user_id=ctx.user.id, profile_version=PROFILE_VERSION, audio=audio, **sched, **target,
    ).returning(PostRevision)).scalar_one()
    for pos, aid in enumerate(asset_ids, start=1):
        db.execute(insert(PostMediaItem).values(client_id=ctx.client.id, revision_id=rev.id, asset_id=aid,
                                                position=pos))
    return rev


def _out(db: Session, ctx: ClientContext, post: ScheduledPost, rev: PostRevision) -> DraftOut:
    from ..services import drafts
    return drafts.render(db, ctx, post, rev)


def schedule(db: Session, ctx: ClientContext, post_id: uuid.UUID, body: ScheduleIn, *, submit: bool,
             request_id: str | None) -> DraftOut:
    """DRAFT -> PENDING (no review) or DRAFT -> AWAITING_APPROVAL (submit). A client that requires
    review cannot use the direct path."""
    ctx.require("post.submit" if submit else "post.schedule")
    when = resolve_when(body.when)
    lock_client(db, ctx.client.id)
    post, rev = _lock_post(db, ctx, post_id)
    if post.status != "DRAFT":
        raise AppError(409, ErrorCode.INVALID_TRANSITION, f"A post in status {post.status} cannot be scheduled; "
                       "use reschedule.", details={"status": post.status})
    _check_version(post, body.expected_version)
    if not submit and ctx.client.requires_approval:
        raise AppError(409, ErrorCode.INVALID_TRANSITION, "This client requires approval: submit the post for "
                       "review instead.", details={"status": post.status, "requires_approval": True})
    conn = confirm_destination(lock_destination(db, ctx), body.destination, rev.format)
    assets = _current_assets(db, ctx, rev)
    problems = validate.errors(full_problems(conn=conn, fmt=rev.format, caption=rev.composed_text, assets=assets,
                                             utc=when.utc, now=clock.db_now(db),
                                             audio=audio_state(db, ctx, post, rev.audio, rev.format, assets, conn)))
    if problems:
        raise problems_error(problems, "This post is not ready to be scheduled. Nothing was changed.")
    target_status = "AWAITING_APPROVAL" if submit else "PENDING"
    return _commit_schedule(db, ctx, post, rev, when=when, conn=conn, assets=assets, status=target_status,
                            event="post.submitted" if submit else "post.scheduled", request_id=request_id)


def _commit_schedule(db: Session, ctx: ClientContext, post: ScheduledPost, rev: PostRevision, *, when: Resolved,
                     conn: InstagramConnection, assets: list[UploadAsset], status: str, event: str,
                     request_id: str | None, caption: str | None = None, fmt: str | None = None,
                     keep_format: bool = True) -> DraftOut:
    from ..services.drafts import audit
    new_fmt = rev.format if keep_format else fmt
    new_rev = new_revision(db, ctx, post, caption=rev.composed_text if caption is None else caption, fmt=new_fmt,
                           asset_ids=[a.id for a in assets], when=when, conn=conn, audio=rev.audio)
    updated = db.execute(update(ScheduledPost).where(
        ScheduledPost.id == post.id, ScheduledPost.client_id == ctx.client.id, ScheduledPost.version == post.version,
    ).values(
        status=status, current_revision_no=new_rev.revision_no, scheduled_revision_no=new_rev.revision_no,
        version=ScheduledPost.version + 1, generation=ScheduledPost.generation + 1, updated_at=func.now(),
        scheduled_at=when.utc, format=new_fmt, target_connection_id=conn.id, target_environment=conn.environment,
        target_account_id=conn.provider_account_id, target_connection_generation=conn.generation,
        approved_revision_no=None, approved_generation=None, approved_by_user_id=None, approved_at=None,
        next_action="ENQUEUE" if status == "PENDING" else None,
        next_action_at=when.utc if status == "PENDING" else None,
        dispatch_reason=None, prepared_at=None, resume_step=None,
    ).returning(ScheduledPost)).scalar_one_or_none()
    if updated is None:
        raise AppError(409, ErrorCode.VERSION_CONFLICT, "This post was changed elsewhere. Reload and try again.")
    # Work queued for the old time/revision is closed in the same transaction (the generation moved too).
    from ..dispatch.core import supersede_open_actions
    supersede_open_actions(db, updated.id, ctx.client.id, "post_rescheduled")
    audit(db, ctx, event_type=event, post=updated, from_status=post.status, to_status=status,
          revision_no=new_rev.revision_no, request_id=request_id,
          details={"utc": when.utc.isoformat(), "timezone": when.tz_name, "offset_minutes": when.offset_minutes,
                   "target_environment": conn.environment, "connection_generation": conn.generation,
                   "schedule_generation": updated.generation})
    return _out(db, ctx, updated, new_rev)


def reschedule(db: Session, ctx: ClientContext, post_id: uuid.UUID, body: ScheduleIn,
               request_id: str | None) -> DraftOut:
    """New time for a post that has not been handed off (PENDING, AWAITING_APPROVAL, BLOCKED_AUTH or held
    by the dispatcher): new revision, new schedule generation, approval
    reset (review-required clients go back to AWAITING_APPROVAL). Same destination identity only."""
    ctx.require("post.schedule")
    when = resolve_when(body.when)
    lock_client(db, ctx.client.id)
    post, rev = _lock_post(db, ctx, post_id)
    if post.status not in {s.value for s in RESCHEDULABLE_STATUSES}:
        raise AppError(409, ErrorCode.INVALID_TRANSITION, f"A post in status {post.status} cannot be rescheduled.",
                       details={"status": post.status})
    _check_version(post, body.expected_version)
    conn = confirm_destination(lock_destination(db, ctx), body.destination, rev.format)
    if conn.id != post.target_connection_id or conn.provider_account_id != post.target_account_id \
            or conn.environment != post.target_environment:
        raise AppError(409, ErrorCode.TARGET_CHANGED, "This post was scheduled for a different account. A different "
                       "destination needs a new post and a new review.",
                       details={"scheduled_handle_changed": True})
    assets = _current_assets(db, ctx, rev)
    problems = validate.errors(full_problems(conn=conn, fmt=rev.format, caption=rev.composed_text, assets=assets,
                                             utc=when.utc, now=clock.db_now(db),
                                             audio=audio_state(db, ctx, post, rev.audio, rev.format, assets, conn)))
    if problems:
        raise problems_error(problems, "The post cannot be rescheduled. Nothing was changed.")
    status = "AWAITING_APPROVAL" if ctx.client.requires_approval else "PENDING"
    return _commit_schedule(db, ctx, post, rev, when=when, conn=conn, assets=assets, status=status,
                            event="post.rescheduled", request_id=request_id)


def approve(db: Session, ctx: ClientContext, post_id: uuid.UUID, *, expected_version: int, revision_no: int | None,
            request_id: str | None) -> DraftOut:
    """AWAITING_APPROVAL -> PENDING for exactly the reviewed revision. Time, destination and media are
    checked again, against database time, after the locks are held."""
    from ..services.drafts import audit
    ctx.require("post.approve")
    if revision_no is None:
        raise AppError(422, ErrorCode.VALIDATION_FAILED, "Approval must name the exact revision.",
                       fields=[FieldError(path="body.revision_no", code="required", message="Required.")])
    lock_client(db, ctx.client.id)
    post, rev = _lock_post(db, ctx, post_id)
    if post.status != "AWAITING_APPROVAL":
        raise AppError(409, ErrorCode.INVALID_TRANSITION, f"Only posts awaiting approval can be approved "
                       f"(this one is {post.status}).", details={"status": post.status})
    _check_version(post, expected_version)
    if revision_no != post.current_revision_no:
        raise AppError(409, ErrorCode.REVISION_CONFLICT, "The post changed after you opened it; review the current "
                       "revision.", details={"current_revision": post.current_revision_no})
    conn = lock_destination(db, ctx)
    if conn is None or conn.id != post.target_connection_id or conn.provider_account_id != post.target_account_id \
            or conn.generation != post.target_connection_generation:
        raise AppError(409, ErrorCode.APPROVAL_STALE, "The destination account changed or was disconnected since "
                       "this post was submitted. Reschedule it to confirm the destination.",
                       details={"reason": "target_changed"})
    assets = _current_assets(db, ctx, rev)
    problems = validate.errors(full_problems(conn=conn, fmt=rev.format, caption=rev.composed_text, assets=assets,
                                             utc=rev.scheduled_at, now=clock.db_now(db),
                                             audio=audio_state(db, ctx, post, rev.audio, rev.format, assets, conn)))
    if problems:
        raise problems_error(problems, "This post can no longer be approved as it is. Nothing was changed.",
                             code=ErrorCode.APPROVAL_STALE, status=409)
    updated = db.execute(update(ScheduledPost).where(
        ScheduledPost.id == post.id, ScheduledPost.client_id == ctx.client.id, ScheduledPost.version == post.version,
        ScheduledPost.status == "AWAITING_APPROVAL", ScheduledPost.current_revision_no == revision_no,
    ).values(status="PENDING", version=ScheduledPost.version + 1, updated_at=func.now(),
             approved_revision_no=revision_no, approved_generation=post.generation,
             approved_by_user_id=ctx.user.id, approved_at=func.now(),
             next_action="ENQUEUE", next_action_at=post.scheduled_at).returning(ScheduledPost)).scalar_one_or_none()
    if updated is None:
        raise AppError(409, ErrorCode.VERSION_CONFLICT, "This post was changed elsewhere. Reload and try again.")
    audit(db, ctx, event_type="post.approve", post=updated, from_status="AWAITING_APPROVAL", to_status="PENDING",
          revision_no=revision_no, request_id=request_id, details={"schedule_generation": updated.generation})
    return _out(db, ctx, updated, rev)


def list_range(db: Session, ctx: ClientContext, *, month: str | None, start: datetime | None, end: datetime | None,
               display_tz: str | None, status: str | None, limit: int, offset: int) -> ScheduleListOut:
    ctx.require("post.read")
    tz = display_tz or ctx.client.timezone
    try:
        timeresolve.zone(tz)
        if month:
            if len(month) != 7 or month[4] != "-" or not (month[:4] + month[5:]).isdigit():
                raise TimeProblem("invalid_month", "month", f"'{month}' is not a month like 2027-01.", "Use YYYY-MM.")
            start, end = timeresolve.month_bounds(int(month[:4]), int(month[5:]), tz)
    except TimeProblem as e:
        raise problems_error([Problem(e.code, e.field, e.message, e.fix)], "Invalid range.",
                             code=ErrorCode.VALIDATION_FAILED, prefix="query") from None
    if start is None or end is None or end <= start:
        raise AppError(422, ErrorCode.VALIDATION_FAILED, "Give month=YYYY-MM, or from and to (from < to).")
    base = select(ScheduledPost).where(ScheduledPost.client_id == ctx.client.id, ScheduledPost.scheduled_at >= start,
                                       ScheduledPost.scheduled_at < end)
    counts = {s: n for s, n in db.execute(
        select(ScheduledPost.status, func.count()).where(
            ScheduledPost.client_id == ctx.client.id, ScheduledPost.scheduled_at >= start,
            ScheduledPost.scheduled_at < end).group_by(ScheduledPost.status)).all()}
    q = base.where(ScheduledPost.status == status) if status else base
    total = db.execute(select(func.count()).select_from(q.subquery())).scalar_one()
    posts = db.execute(q.order_by(ScheduledPost.scheduled_at, ScheduledPost.id).limit(limit).offset(offset)).scalars()
    from ..services import drafts
    items = []
    for p in posts:
        rev = db.execute(select(PostRevision).where(PostRevision.post_id == p.id, PostRevision.client_id == p.client_id,
                                                    PostRevision.revision_no == p.current_revision_no)).scalar_one()
        items.append(drafts.render(db, ctx, p, rev, display_tz=tz))
    iso = lambda d: d.astimezone(timeresolve.UTC).isoformat().replace("+00:00", "Z")  # noqa: E731
    return ScheduleListOut(items=items, counts=counts, range_start_utc=iso(start), range_end_utc=iso(end),
                           display_timezone=tz, limit=limit, offset=offset, total=total)
