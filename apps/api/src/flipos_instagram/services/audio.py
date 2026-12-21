"""Post audio: the client's music library, render requests, and Instagram's own audio.

Two separate things, never mixed up:
- UPLOADED music (this client's files, with a recorded confirmation of commercial rights) is mixed into a new video by
  the media worker. It works for any video, and for one image turned explicitly into a Reel.
- INSTAGRAM audio is only referenced by id in the Reel request. It exists only when the server is live, the capability
  is switched on and the connected account can use it. Nothing is downloaded, and nothing is invented when it is off.
"""

from __future__ import annotations

import hashlib
import json
import uuid

from sqlalchemy import func, insert, or_, select, update
from sqlalchemy.orm import Session

from ..auth import ClientContext
from ..domain.states import EDITABLE_STATUSES
from ..errors import AppError, ErrorCode, FieldError, not_found
from ..media import attach
from ..media.uploads import lock_client
from ..models import (
    AudioTrack,
    InstagramConnection,
    MediaRender,
    PostRevision,
    PublishAuditLog,
    ScheduledPost,
    UploadAsset,
)
from ..providers import publishing as pub
from ..scheduling.validate import Problem
from ..schemas import (
    AudioCapabilitiesOut,
    AudioRenderIn,
    AudioRenderOut,
    AudioTrackIn,
    AudioTrackOut,
    InstagramAudioOut,
)
from ..security import rate_limiter
from ..settings import get_settings

IMAGE_REEL_MIN_MS, IMAGE_REEL_MAX_MS, IMAGE_REEL_DEFAULT_MS = 3_000, 90_000, 15_000
MIN_CLIP_MS = 1_000
OPEN = ("QUEUED", "RUNNING")
RENDER_FALLBACK = "The video could not be created. The original is unchanged."
RENDER_MESSAGES = {
    "source_unavailable": "The original file is no longer stored. Attach it again.",
    "source_changed": "The stored file does not match its verified copy. Upload it again.",
    "render_timeout": "Creating the video took too long and was stopped. Try a shorter or smaller file.",
    "render_resource_limit": "Creating the video needed more resources than allowed. Try a smaller file.",
    "render_failed": "The audio could not be added to this file. The original is unchanged.",
    "render_too_large": "The finished video is larger than the allowed size.",
    "render_verification_failed": "The finished video did not pass its checks and was discarded.",
    "storage_unavailable": "Media storage is temporarily unavailable.",
    "storage_full": "Media storage is full.",
    "quota_exceeded": "This client's media space is full.",
}
INSTAGRAM_LIMITATIONS = [
    "Reels only: Instagram does not offer this for images, carousels or Stories.",
    "Instagram decides which part of the track plays; the start point cannot be chosen here.",
    "The finished Reel with this audio cannot be previewed before it is published.",
    "Availability is checked again just before publishing. If the track is gone, the post is held for you.",
]


def _audit(db: Session, ctx: ClientContext, event: str, request_id: str | None, details: dict,
           post_id: uuid.UUID | None = None) -> None:
    db.execute(insert(PublishAuditLog).values(
        client_id=ctx.client.id, post_id=post_id, actor_type="USER", actor_user_id=ctx.user.id, event_type=event,
        request_id=request_id, details=details))


# --------------------------------------------------------------------------------------------- library
def track_out(t: AudioTrack, a: UploadAsset) -> AudioTrackOut:
    return AudioTrackOut(id=t.id, asset_id=a.id, title=t.title, artist=t.artist, duration_ms=a.duration_ms or 0,
                         content_type=a.content_type, byte_size=a.byte_size, rights_basis=t.rights_basis,
                         rights_note=t.rights_note, rights_confirmed_at=t.rights_confirmed_at, created_at=t.created_at)


def list_tracks(db: Session, ctx: ClientContext) -> list[AudioTrackOut]:
    ctx.require("asset.read")
    rows = db.execute(select(AudioTrack, UploadAsset).join(
        UploadAsset, (UploadAsset.id == AudioTrack.asset_id) & (UploadAsset.client_id == AudioTrack.client_id))
        .where(AudioTrack.client_id == ctx.client.id, AudioTrack.archived_at.is_(None), UploadAsset.status == "READY")
        .order_by(AudioTrack.created_at.desc()).limit(500)).all()
    return [track_out(t, a) for t, a in rows]


def add_track(db: Session, ctx: ClientContext, body: AudioTrackIn, request_id: str | None) -> AudioTrackOut:
    """Only a verified upload of this client, and only with the rights confirmation (who and when are recorded)."""
    ctx.require("asset.upload")
    lock_client(db, ctx.client.id)
    a = db.execute(select(UploadAsset).where(UploadAsset.id == body.asset_id, UploadAsset.client_id == ctx.client.id)
                   .with_for_update(read=True)).scalar_one_or_none()
    if a is None or a.kind != "AUDIO" or a.status != "READY":
        raise AppError(422, ErrorCode.ASSET_UNAVAILABLE, "This is not a verified audio file of this client.",
                       fields=[FieldError(path="body.asset_id", code="asset_unavailable", message="Upload it again.")])
    old = db.execute(select(AudioTrack).where(AudioTrack.asset_id == a.id)).scalar_one_or_none()
    if old is not None and old.archived_at is None:
        return track_out(old, a)
    values = dict(title=body.title, artist=body.artist, rights_basis=body.rights_basis, rights_note=body.rights_note,
                  rights_confirmed_by_user_id=ctx.user.id, rights_confirmed_at=func.now(), archived_at=None)
    if old is not None:
        t = db.execute(update(AudioTrack).where(AudioTrack.id == old.id).values(**values)
                       .returning(AudioTrack).execution_options(populate_existing=True)).scalar_one()
    else:
        t = db.execute(insert(AudioTrack).values(client_id=ctx.client.id, asset_id=a.id, **values)
                       .returning(AudioTrack)).scalar_one()
    _audit(db, ctx, "audio.track_added", request_id,
           {"track_id": str(t.id), "asset_id": str(a.id), "rights_basis": t.rights_basis})
    out = track_out(t, a)
    db.commit()
    return out


def archive_track(db: Session, ctx: ClientContext, track_id: uuid.UUID, request_id: str | None) -> None:
    """Take a track out of the library. Videos already made with it are separate files and stay as they are."""
    ctx.require("asset.upload")
    done = db.execute(update(AudioTrack).where(AudioTrack.id == track_id, AudioTrack.client_id == ctx.client.id,
                                               AudioTrack.archived_at.is_(None))
                      .values(archived_at=func.now()).returning(AudioTrack.id)).scalar_one_or_none()
    if done is None:
        raise not_found("Track")
    _audit(db, ctx, "audio.track_archived", request_id, {"track_id": str(track_id)})
    db.commit()


# --------------------------------------------------------------------------------------------- renders
def render_out(r: MediaRender) -> AudioRenderOut:
    failed = r.status == "FAILED"
    return AudioRenderOut(id=r.id, kind=r.kind, status=r.status, source_asset_id=r.source_asset_id,
                          output_asset_id=r.output_asset_id, config=r.config, created_at=r.created_at,
                          error_code=r.error_code if failed else None,
                          error_message=RENDER_MESSAGES.get(r.error_code or "", RENDER_FALLBACK) if failed else None)


def _post(db: Session, ctx: ClientContext, post_id: uuid.UUID) -> ScheduledPost:
    p = db.execute(select(ScheduledPost).where(ScheduledPost.id == post_id, ScheduledPost.client_id == ctx.client.id)
                   .execution_options(populate_existing=True)).scalar_one_or_none()
    if p is None:
        raise not_found("Draft")
    return p


def list_renders(db: Session, ctx: ClientContext, post_id: uuid.UUID) -> list[AudioRenderOut]:
    ctx.require("post.read")
    _post(db, ctx, post_id)
    return [render_out(r) for r in db.execute(select(MediaRender).where(
        MediaRender.post_id == post_id, MediaRender.client_id == ctx.client.id)
        .order_by(MediaRender.created_at.desc()).limit(20)).scalars()]


def _bad(path: str, code: str, message: str) -> AppError:
    return AppError(422, ErrorCode.MEDIA_INVALID, message,
                    fields=[FieldError(path=f"body.{path}", code=code, message=message)])


def request_render(db: Session, ctx: ClientContext, post_id: uuid.UUID, body: AudioRenderIn,
                   request_id: str | None) -> AudioRenderOut:
    """Queue one render for a file of this post. The post itself does not change: the finished video is only used
    when someone saves it into the post."""
    ctx.require("post.update")
    s = get_settings()
    lock_client(db, ctx.client.id)
    post = _post(db, ctx, post_id)
    if post.status not in {x.value for x in EDITABLE_STATUSES} or post.publish_barrier_at is not None:
        raise AppError(409, ErrorCode.INVALID_TRANSITION, f"A post in status {post.status} cannot be edited.",
                       details={"status": post.status})
    rev = db.execute(select(PostRevision).where(PostRevision.post_id == post.id, PostRevision.client_id == ctx.client.id,
                                                PostRevision.revision_no == post.current_revision_no)).scalar_one()
    allowed = {a.id for _, a in attach.items_for_revision(db, ctx.client.id, rev.id)}
    allowed |= set(db.execute(select(MediaRender.source_asset_id).where(
        MediaRender.post_id == post.id, MediaRender.client_id == ctx.client.id,
        MediaRender.output_asset_id.in_(allowed))).scalars())    # change the sound again from the original file
    src = db.execute(select(UploadAsset).where(UploadAsset.id == body.source_asset_id,
                                               UploadAsset.client_id == ctx.client.id)).scalar_one_or_none()
    if src is None or src.id not in allowed or src.status != "READY" or src.width is None:
        raise _bad("source_asset_id", "asset_unavailable",
                   "Choose a verified image or video that is saved in this post.")
    track = None
    if body.track_id is not None:
        track = db.execute(select(UploadAsset).join(AudioTrack, AudioTrack.asset_id == UploadAsset.id).where(
            AudioTrack.id == body.track_id, AudioTrack.client_id == ctx.client.id, AudioTrack.archived_at.is_(None),
            UploadAsset.client_id == ctx.client.id, UploadAsset.status == "READY")).scalar_one_or_none()
        if track is None:
            raise _bad("track_id", "track_unavailable", "This track is not in the client's music library.")
    kind = "IMAGE_REEL" if src.kind == "IMAGE" else "VIDEO_MIX"
    if kind == "IMAGE_REEL":
        if not body.image_to_reel:
            raise _bad("image_to_reel", "confirmation_required",
                       "Adding music to an image creates a video Reel. Confirm that first.")
        if track is None:
            raise _bad("track_id", "track_required", "Choose a track for the Reel.")
        if src.content_type != "image/jpeg":
            raise _bad("source_asset_id", "asset_unavailable", "Upload this image again before making a Reel from it.")
    start = end = 0
    if track is not None:
        start = body.start_ms
        end = min(body.end_ms if body.end_ms is not None else (track.duration_ms or 0), track.duration_ms or 0)
        if end - start < MIN_CLIP_MS:
            raise _bad("start_ms", "clip_too_short", "Select at least one second of the track.")
    cfg = {"start_ms": start, "end_ms": end, "music_volume": body.music_volume, "original_volume": body.original_volume,
           "mute_original": body.mute_original, "fade_in_ms": body.fade_in_ms, "fade_out_ms": body.fade_out_ms}
    if kind == "IMAGE_REEL":
        cfg |= {"duration_ms": body.duration_ms or max(IMAGE_REEL_MIN_MS, min(end - start, IMAGE_REEL_DEFAULT_MS)),
                "original_volume": 0, "mute_original": True}
        if not IMAGE_REEL_MIN_MS <= cfg["duration_ms"] <= IMAGE_REEL_MAX_MS:
            raise _bad("duration_ms", "duration_out_of_range", "The Reel must be 3 to 90 seconds long.")
    elif track is None and not body.mute_original and body.original_volume == 100:
        raise _bad("track_id", "nothing_to_do", "Choose a track, or change the original sound.")
    digest = hashlib.sha256(json.dumps([str(src.id), str(track.id) if track else None, kind, cfg],
                                       sort_keys=True).encode()).hexdigest()
    same = db.execute(select(MediaRender).outerjoin(UploadAsset, UploadAsset.id == MediaRender.output_asset_id).where(
        MediaRender.post_id == post.id, MediaRender.client_id == ctx.client.id, MediaRender.config_hash == digest,
        or_(MediaRender.status.in_(OPEN), UploadAsset.status == "READY"))
        .order_by(MediaRender.created_at.desc()).limit(1)).scalar_one_or_none()
    if same is not None:
        out = render_out(same)
        db.rollback()
        return out
    open_ = db.execute(select(func.count()).select_from(MediaRender).where(
        MediaRender.client_id == ctx.client.id, MediaRender.status.in_(OPEN))).scalar_one()
    if open_ >= s.audio_render_max_open:
        raise AppError(429, ErrorCode.TOO_MANY_UPLOADS, "Other videos of this client are still being created. "
                       "Wait for one to finish.", details={"limit": s.audio_render_max_open})
    r = db.execute(insert(MediaRender).values(
        client_id=ctx.client.id, post_id=post.id, kind=kind, source_asset_id=src.id,
        audio_asset_id=track.id if track else None, config=cfg, config_hash=digest, created_by_user_id=ctx.user.id,
        max_attempts=s.media_job_max_attempts).returning(MediaRender)).scalar_one()
    _audit(db, ctx, "audio.render_requested", request_id, {"render_id": str(r.id), "kind": kind}, post.id)
    out = render_out(r)
    db.commit()
    return out


# ----------------------------------------------------------------------------------- choice on a revision
def audio_problems(db: Session, *, client_id: uuid.UUID, post_id: uuid.UUID, audio: dict | None, fmt: str | None,
                   asset_ids: list[uuid.UUID], conn: InstagramConnection | None = None,
                   check_open: bool = True) -> list[Problem]:
    """Why this post's audio is not ready to be scheduled or published. Used on save, at scheduling and approval, and
    again by the dispatcher before anything is sent."""
    if check_open and db.execute(select(func.count()).select_from(MediaRender).where(
            MediaRender.post_id == post_id, MediaRender.client_id == client_id,
            MediaRender.status.in_(OPEN))).scalar_one():
        return [Problem("audio_processing", "audio", "A new version of this post's audio is still being created.",
                        "Wait for it to finish, then use it or keep the current media.")]
    if not audio:
        return []
    if audio.get("mode") == "mixed":
        r = db.execute(select(MediaRender).where(MediaRender.id == uuid.UUID(str(audio["render_id"])),
                                                 MediaRender.client_id == client_id, MediaRender.post_id == post_id)
                       ).scalar_one_or_none()
        if r is None or r.status != "DONE":
            return [Problem("audio_not_ready", "audio", "The video with the selected audio is not finished.",
                            "Create it again, or use the original audio.")]
        if r.output_asset_id not in asset_ids:
            return [Problem("audio_media_mismatch", "audio",
                            "The attached media is not the video with the selected audio.",
                            "Attach the finished video, or use the original audio.")]
        if r.kind == "IMAGE_REEL" and fmt != "REEL":
            return [Problem("audio_needs_reel", "format", "An image with music is published as a Reel.",
                            "Choose the Reel format.")]
    elif audio.get("mode") == "instagram":
        if fmt != "REEL":
            return [Problem("instagram_audio_reels_only", "audio", "Instagram audio works on Reels only.",
                            "Choose the Reel format, or use uploaded music.")]
        why = instagram_unavailable(conn)
        if why:
            return [Problem("instagram_audio_unavailable", "audio", why, "Use uploaded music or the original audio.")]
    return []


def resolve_choice(db: Session, ctx: ClientContext, post_id: uuid.UUID, choice: dict | None, fmt: str | None,
                   asset_ids: list[uuid.UUID], conn: InstagramConnection | None) -> dict | None:
    """The value stored with the revision. Raises when the choice cannot be saved."""
    if choice is None or choice.get("mode") == "original":
        return None
    problems = audio_problems(db, client_id=ctx.client.id, post_id=post_id, audio=choice, fmt=fmt, asset_ids=asset_ids,
                              conn=conn, check_open=False)
    if problems:
        raise AppError(422, ErrorCode.MEDIA_INVALID, f"{problems[0].message} Nothing was changed.",
                       fields=[FieldError(path=f"body.{p.field}", code=p.code, message=f"{p.message} {p.fix}")
                               for p in problems])
    return choice


# ----------------------------------------------------------------------------------- Instagram's own audio
def instagram_unavailable(conn: InstagramConnection | None) -> str | None:
    s = get_settings()
    if s.instagram_provider_mode != "live":
        return "Instagram audio needs a live Instagram connection. This server does not have one."
    if not s.instagram_native_audio_enabled:
        return "Instagram audio is not switched on for this server: it has not been verified for this company's account."
    if conn is None or conn.environment != "live" or conn.status != "ACTIVE":
        return "Connect the client's Instagram account first."
    return None


def capabilities(db: Session, ctx: ClientContext) -> AudioCapabilitiesOut:
    ctx.require("asset.read")
    from .connections import live_connection
    s = get_settings()
    why = instagram_unavailable(live_connection(db, ctx.client.id))
    return AudioCapabilitiesOut(max_bytes=s.audio_max_bytes, max_duration_ms=s.audio_max_duration_seconds * 1000,
                                image_reel_min_ms=IMAGE_REEL_MIN_MS, image_reel_max_ms=IMAGE_REEL_MAX_MS,
                                instagram_available=why is None, instagram_unavailable_reason=why,
                                instagram_limitations=INSTAGRAM_LIMITATIONS)


def search_instagram(db: Session, ctx: ClientContext, audio_type: str, query: str | None) -> list[InstagramAudioOut]:
    ctx.require("post.update")
    from . import connections as svc
    conn = svc.live_connection(db, ctx.client.id)
    why = instagram_unavailable(conn)
    if why or conn is None:
        raise AppError(409, ErrorCode.CAPABILITY_UNSUPPORTED, why or "Instagram audio is not available.")
    wait = rate_limiter.check(f"ig-audio:{ctx.auth.session.id}", 20)
    if wait is not None:
        raise AppError(429, ErrorCode.RATE_LIMITED, "Too many searches. Wait a moment.",
                       headers={"Retry-After": str(wait)})
    token, account = svc._load_credential(db, svc._ring(), conn, "user"), conn.provider_account_id
    db.rollback()       # no transaction during the network call
    if not token:
        raise AppError(409, ErrorCode.CAPABILITY_UNSUPPORTED, "Reconnect the Instagram account to use Instagram audio.")
    try:
        items = pub.get_audio_client().search_audio(token=token, account_id=account, audio_type=audio_type, query=query)
    except pub.PublishDisabled:
        raise AppError(409, ErrorCode.CAPABILITY_UNSUPPORTED, "Instagram audio is not available.") from None
    except pub.PublishError as e:
        if e.category in ("auth", "rejected"):
            raise AppError(409, ErrorCode.CAPABILITY_UNSUPPORTED,
                           "Instagram did not allow audio search for this account.", details={"code": e.code}) from None
        raise AppError(503, ErrorCode.PROVIDER_UNAVAILABLE, "Instagram audio could not be loaded. Try again shortly.",
                       details={"code": e.code}) from None
    return [InstagramAudioOut(audio_id=i.audio_id, title=i.title, artist=i.artist, duration_ms=i.duration_ms,
                              audio_type=i.audio_type, artwork_url=i.artwork_url, preview_url=i.preview_url)
            for i in items[:50]]
