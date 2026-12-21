"""Upload attempts: presign (with an atomic quota reservation), the local capability check for the
streaming PUT, completion (one authoritative snapshot), status, cancel and retry.

Concurrency rules
 * Per-client advisory lock (namespace 727003) serializes quota reservations, attachment of assets to
   drafts and cleanup's purge decisions. It is held only for short metadata transactions, never while
   bytes are copied or parsed.
 * Completion copies bytes with NO transaction open, then commits with
   ``UPDATE ... WHERE status='ISSUED' AND snapshot_key IS NULL``: concurrent completions race on that
   row and exactly one snapshot wins; the losers delete their copies and report the winner's status.
 * Quota is released with ``WHERE quota_released_at IS NULL``, so it is released exactly once.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..auth import ClientContext
from ..errors import AppError, ErrorCode, FieldError, not_found
from ..models import MediaJob, MediaUpload, UploadAsset
from ..schemas import AssetOut, MediaErrorOut, PutInstructionsOut, UploadOut, UploadRequestIn
from ..security import rate_limiter
from ..settings import get_settings
from . import clock, messages, signing
from . import storage as st
from .profiles import AUDIO_TYPES, IMAGE_TYPES, VIDEO_TYPES

log = logging.getLogger("flipos.media")
LOCK_NS = 727003
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def lock_client(db: Session, client_id: uuid.UUID) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:ns, hashtext(:cid))"), {"ns": LOCK_NS, "cid": str(client_id)})


def clean_filename(name: str) -> str | None:
    base = re.split(r"[\\/]", name or "")[-1]
    base = _CTRL.sub("", base).strip()[:255]
    return base or None


def kind_for(content_type: str) -> str | None:
    if content_type in IMAGE_TYPES:
        return "IMAGE"
    if content_type in VIDEO_TYPES:
        return "VIDEO"
    if content_type in AUDIO_TYPES:
        return "AUDIO"
    return None


def _storage_error(e: st.StorageError) -> AppError:
    if isinstance(e, st.StorageFull):
        return AppError(507, ErrorCode.STORAGE_FULL, "Media storage is full. Nothing was saved; your draft is "
                        "unchanged. Free space or ask an operator, then retry.")
    if isinstance(e, st.StorageMisconfigured):
        return AppError(503, ErrorCode.STORAGE_UNAVAILABLE, "Media storage is not configured on this server. "
                        "Drafts still work without media.")
    return AppError(503, ErrorCode.STORAGE_UNAVAILABLE, "Media storage is temporarily unavailable. Your draft is "
                    "unchanged; retry shortly.")


def _signing_unavailable() -> AppError:
    return AppError(503, ErrorCode.STORAGE_UNAVAILABLE, "Uploads are not configured on this server "
                    "(MEDIA_SIGNING_KEY missing). Drafts still work without media.")


def release_quota(db: Session, upload_id: uuid.UUID) -> bool:
    """Exactly once: returns True only for the call that released it."""
    r = db.execute(update(MediaUpload).where(MediaUpload.id == upload_id, MediaUpload.quota_released_at.is_(None))
                   .values(quota_released_at=func.now(), updated_at=func.now()).returning(MediaUpload.id))
    return r.scalar_one_or_none() is not None


def close_upload(db: Session, upload_id: uuid.UUID, *, to: str, code: str | None,
                 from_statuses: tuple[str, ...]) -> bool:
    """Move an open upload to a closed status and release its reservation in ONE statement (the
    reservation is released at most once thanks to COALESCE). False if it was no longer in from_statuses."""
    r = db.execute(update(MediaUpload).where(MediaUpload.id == upload_id, MediaUpload.status.in_(from_statuses))
                   .values(status=to, error_code=code, finished_at=func.now(), updated_at=func.now(),
                           quota_released_at=func.coalesce(MediaUpload.quota_released_at, func.now()))
                   .returning(MediaUpload.id))
    return r.scalar_one_or_none() is not None


def _expire_stale(db: Session, client_id: uuid.UUID) -> int:
    grace = timedelta(seconds=get_settings().media_complete_grace_seconds)
    ids = db.execute(update(MediaUpload).where(
        MediaUpload.client_id == client_id, MediaUpload.status == "ISSUED",
        MediaUpload.expires_at < clock.now() - grace,
    ).values(status="EXPIRED", error_code="expired", finished_at=func.now(), updated_at=func.now(),
             quota_released_at=func.coalesce(MediaUpload.quota_released_at, func.now()))
        .returning(MediaUpload.id)).scalars().all()
    return len(ids)


def usage_bytes(db: Session, client_id: uuid.UUID) -> int:
    reserved = db.execute(select(func.coalesce(func.sum(MediaUpload.reserved_bytes), 0)).where(
        MediaUpload.client_id == client_id, MediaUpload.quota_released_at.is_(None))).scalar_one()
    stored = db.execute(select(func.coalesce(func.sum(UploadAsset.byte_size), 0)).where(
        UploadAsset.client_id == client_id, UploadAsset.status == "READY")).scalar_one()
    return int(reserved) + int(stored)


def asset_out(a: UploadAsset, with_compat: bool = True) -> AssetOut:
    from .attach import compatibility  # local import: attach depends on schemas too

    out = AssetOut.model_validate(a, from_attributes=True)
    out.notes = list(a.notes or [])
    if with_compat and a.status == "READY" and a.width is not None:
        out.compatibility = compatibility(a)
    return out


def upload_out(db: Session, up: MediaUpload, put: st.PresignedPut | None = None) -> UploadOut:
    err = None
    if up.error_code and up.status in ("REJECTED", "FAILED", "EXPIRED", "CANCELLED"):
        actual = _actual_type_hint(db, up) if up.error_code in ("type_mismatch", "unsupported_type") else None
        msg, remedy = messages.rejection(up.error_code, declared=up.declared_content_type, actual=actual)
        err = MediaErrorOut(code=up.error_code, message=msg, remedy=remedy)
    asset = None
    if up.status == "READY" and up.asset_id:
        a = db.execute(select(UploadAsset).where(UploadAsset.id == up.asset_id,
                                                 UploadAsset.client_id == up.client_id)).scalar_one_or_none()
        asset = asset_out(a) if a else None
    return UploadOut(
        upload_id=up.id, status=up.status, purpose=up.purpose, content_type=up.declared_content_type,
        declared_size=up.declared_size, filename=up.display_filename, generation=up.generation,
        replaces_upload_id=up.replaces_upload_id, expires_at=up.expires_at, error=err, asset=asset,
        put=None if put is None else PutInstructionsOut(url=put.url, method="PUT", headers=put.headers,
                                                         expires_at=put.expires_at, max_bytes=put.max_bytes))


def _actual_type_hint(db: Session, up: MediaUpload) -> str | None:
    # The worker records the sniffed type of a mismatch in the job's last_error_code ("type_mismatch:<ct>").
    code = db.execute(select(MediaJob.last_error_code).where(MediaJob.upload_id == up.id)).scalar_one_or_none()
    if code and code.startswith("type_mismatch:"):
        return code.split(":", 1)[1]
    return None


def _load(db: Session, ctx: ClientContext, upload_id: uuid.UUID, *, lock: bool = False) -> MediaUpload:
    q = select(MediaUpload).where(MediaUpload.id == upload_id, MediaUpload.client_id == ctx.client.id)
    if lock:
        q = q.with_for_update()
    up = db.execute(q).scalar_one_or_none()
    if up is None:
        raise not_found("Upload")
    return up


def _validate_request(body: UploadRequestIn) -> str:
    s = get_settings()
    kind = kind_for(body.content_type)
    if kind is None or (kind == "AUDIO") != (body.purpose == "AUDIO"):
        raise AppError(422, ErrorCode.UNSUPPORTED_TYPE, "This file type is not supported.",
                       fields=[FieldError(path="body.content_type", code="unsupported_type",
                                          message="Upload an MP3, WAV or M4A file." if body.purpose == "AUDIO"
                                          else "Upload a JPEG or PNG image, or an MP4 or MOV video.")])
    if body.size == 0:
        msg, remedy = messages.rejection("empty_file")
        raise AppError(422, ErrorCode.MEDIA_REJECTED, msg,
                       fields=[FieldError(path="body.size", code="empty_file", message=remedy)])
    limit = {"IMAGE": s.media_max_image_bytes, "VIDEO": s.media_max_video_bytes, "AUDIO": s.audio_max_bytes}[kind]
    if body.size > limit:
        raise AppError(422, ErrorCode.TOO_LARGE, f"This {kind.lower()} is larger than the {limit:,}-byte limit.",
                       fields=[FieldError(path="body.size", code="too_large",
                                          message="Use a smaller file.")], details={"max_bytes": limit})
    if body.purpose == "REEL" and kind != "VIDEO":
        raise AppError(422, ErrorCode.MEDIA_INVALID, "Reels need a video.",
                       fields=[FieldError(path="body.purpose", code="kind_not_allowed", message="Choose a video.")])
    if body.purpose == "FEED_IMAGE" and kind != "IMAGE":
        raise AppError(422, ErrorCode.MEDIA_INVALID, "Feed image posts need an image.",
                       fields=[FieldError(path="body.purpose", code="kind_not_allowed", message="Choose an image.")])
    return kind


def _reserve(db: Session, ctx: ClientContext, body: UploadRequestIn, *, generation: int = 1,
             replaces: uuid.UUID | None = None) -> MediaUpload:
    """Inside the caller's transaction and the client lock."""
    s = get_settings()
    _expire_stale(db, ctx.client.id)
    open_count = db.execute(select(func.count()).select_from(MediaUpload).where(
        MediaUpload.client_id == ctx.client.id, MediaUpload.status.in_(("ISSUED", "RECEIVED", "VERIFYING")),
    )).scalar_one()
    if open_count >= s.media_max_open_uploads:
        raise AppError(429, ErrorCode.TOO_MANY_UPLOADS, "Too many uploads are in progress for this client. "
                       "Finish or cancel some first.", details={"limit": s.media_max_open_uploads})
    used = usage_bytes(db, ctx.client.id)
    if used + body.size > s.media_client_quota_bytes:
        raise AppError(409, ErrorCode.QUOTA_EXCEEDED, "This client's local media budget is full.",
                       details={"used_bytes": used, "quota_bytes": s.media_client_quota_bytes,
                                "requested_bytes": body.size})
    upload_id = uuid.uuid4()
    up = MediaUpload(
        id=upload_id, client_id=ctx.client.id, created_by_user_id=ctx.user.id, purpose=body.purpose,
        declared_content_type=body.content_type, declared_size=body.size,
        display_filename=clean_filename(body.filename), staging_key=st.staging_key(ctx.client.id, upload_id),
        status="ISSUED", generation=generation, replaces_upload_id=replaces,
        expires_at=clock.now() + timedelta(seconds=s.media_upload_ttl_seconds), reserved_bytes=body.size)
    db.add(up)
    db.flush()
    return up


def _presign(storage: st.Storage, up: MediaUpload) -> st.PresignedPut:
    try:
        return storage.presign_put(upload_id=up.id, key=up.staging_key, content_type=up.declared_content_type,
                                   content_length=up.declared_size, expires_at=up.expires_at)
    except signing.SigningKeyMissing:
        raise _signing_unavailable() from None


def _rate_limit(ctx: ClientContext) -> None:
    wait = rate_limiter.check(f"media:{ctx.auth.session.id}", get_settings().media_uploads_per_minute)
    if wait is not None:
        raise AppError(429, ErrorCode.RATE_LIMITED, "Too many uploads started. Wait a moment.",
                       headers={"Retry-After": str(wait)})


def _storage() -> st.Storage:
    try:
        return st.get_storage()
    except st.StorageError as e:
        raise _storage_error(e) from None


def presign(db: Session, ctx: ClientContext, body: UploadRequestIn) -> UploadOut:
    ctx.require("asset.upload")
    _validate_request(body)
    _rate_limit(ctx)
    storage = _storage()
    if storage.backend == "local":
        try:
            signing.sign("probe")
        except signing.SigningKeyMissing:
            raise _signing_unavailable() from None
    lock_client(db, ctx.client.id)
    up = _reserve(db, ctx, body)
    put = _presign(storage, up)
    db.commit()
    log.info("media upload issued upload_id=%s client_id=%s purpose=%s", up.id, ctx.client.id, up.purpose)
    return upload_out(db, up, put)


def retry(db: Session, ctx: ClientContext, upload_id: uuid.UUID) -> UploadOut:
    """Clean retry after an expired URL, an interrupted transfer or a temporary failure: closes the old
    attempt (releasing its reservation exactly once) and issues a new generation with the same
    declaration."""
    ctx.require("asset.upload")
    _rate_limit(ctx)
    storage = _storage()
    lock_client(db, ctx.client.id)
    old = _load(db, ctx, upload_id, lock=True)
    if old.created_by_user_id != ctx.user.id:
        raise AppError(403, ErrorCode.FORBIDDEN, "Only the person who started this upload can retry it.")
    if old.status not in ("ISSUED", "EXPIRED", "FAILED", "CANCELLED"):
        raise AppError(409, ErrorCode.UPLOAD_NOT_OPEN, f"An upload in status {old.status} cannot be retried.",
                       details={"status": old.status})
    close_upload(db, old.id, to="CANCELLED", code="replaced", from_statuses=("ISSUED",))
    release_quota(db, old.id)  # no-op if already released (EXPIRED/FAILED/CANCELLED)
    body = UploadRequestIn(filename=old.display_filename or "", content_type=old.declared_content_type,
                           size=old.declared_size, purpose=old.purpose)  # type: ignore[arg-type]
    new = _reserve(db, ctx, body, generation=old.generation + 1, replaces=old.id)
    put = _presign(storage, new)
    db.commit()
    _best_effort_delete(storage, old.staging_key)
    return upload_out(db, new, put)


def status(db: Session, ctx: ClientContext, upload_id: uuid.UUID) -> UploadOut:
    ctx.require("asset.read")
    return upload_out(db, _load(db, ctx, upload_id))


def cancel(db: Session, ctx: ClientContext, upload_id: uuid.UUID) -> UploadOut:
    ctx.require("asset.upload")
    lock_client(db, ctx.client.id)
    up = _load(db, ctx, upload_id, lock=True)
    if up.created_by_user_id != ctx.user.id:
        raise AppError(403, ErrorCode.FORBIDDEN, "Only the person who started this upload can cancel it.")
    close_upload(db, up.id, to="CANCELLED", code="cancelled", from_statuses=("ISSUED", "RECEIVED", "VERIFYING"))
    db.commit()
    db.refresh(up)
    try:
        storage = st.get_storage()
        _best_effort_delete(storage, up.staging_key)
    except st.StorageError:
        pass
    return upload_out(db, up)


def _best_effort_delete(storage: st.Storage, key: str | None) -> None:
    if not key:
        return
    try:
        storage.delete(key)
    except st.StorageError:
        log.warning("media cleanup deferred: delete failed (will be reclaimed by media-cleanup)")


def complete(db: Session, ctx: ClientContext, upload_id: uuid.UUID) -> UploadOut:
    ctx.require("asset.upload")
    s = get_settings()
    up = _load(db, ctx, upload_id)
    if up.created_by_user_id != ctx.user.id:
        raise AppError(403, ErrorCode.FORBIDDEN, "Only the person who started this upload can complete it.")
    if up.status in ("RECEIVED", "VERIFYING", "READY", "REJECTED", "FAILED"):
        return upload_out(db, up)  # replay: same logical result
    if up.status in ("EXPIRED", "CANCELLED"):
        raise AppError(409, ErrorCode.UPLOAD_NOT_OPEN, "This upload is no longer open. Retry the upload.",
                       details={"status": up.status, "retry": True})
    if clock.now() > up.expires_at + timedelta(seconds=s.media_complete_grace_seconds):
        lock_client(db, ctx.client.id)
        close_upload(db, up.id, to="EXPIRED", code="expired", from_statuses=("ISSUED",))
        db.commit()
        raise AppError(409, ErrorCode.UPLOAD_EXPIRED, "The upload link expired. Retry the upload.",
                       details={"retry": True})
    staging, declared, client_id = up.staging_key, up.declared_size, up.client_id
    db.rollback()  # no transaction or lock is held while bytes are copied
    storage = _storage()
    try:
        size = storage.stat(staging)
    except st.StorageError as e:
        raise _storage_error(e) from None
    if size is None:   # another completion may have finished meanwhile and removed the staging object
        db.expire_all()
        up = _load(db, ctx, upload_id)
        if up.status in ("RECEIVED", "VERIFYING", "READY", "REJECTED", "FAILED"):
            return upload_out(db, up)
        db.rollback()
    if size is None or size < declared:
        received = size or 0
        raise AppError(409, ErrorCode.UPLOAD_INCOMPLETE,
                       f"Only {received:,} of {declared:,} bytes arrived. Send the file again (the same link works "
                       "until it expires) or retry the upload.",
                       details={"received_bytes": received, "declared_bytes": declared, "retry": True})
    if size > declared:
        return _reject_now(db, ctx, upload_id, "too_large")
    token = st.unique_token()
    snap = st.snapshot_key(client_id, upload_id, token)
    try:
        copied = storage.copy_bounded(staging, snap, declared)
    except st.ObjectTooLarge:
        return _reject_now(db, ctx, upload_id, "too_large")
    except st.ObjectMissing:
        db.expire_all()
        up = _load(db, ctx, upload_id)
        if up.status in ("RECEIVED", "VERIFYING", "READY", "REJECTED", "FAILED"):
            return upload_out(db, up)   # another completion won: converge on its result
        raise AppError(409, ErrorCode.UPLOAD_INCOMPLETE, "No bytes arrived for this upload. Send the file again.",
                       details={"received_bytes": 0, "declared_bytes": declared, "retry": True}) from None
    except st.StorageError as e:
        raise _storage_error(e) from None
    if copied != declared:  # staging object changed under us
        _best_effort_delete(storage, snap)
        raise AppError(409, ErrorCode.UPLOAD_INCOMPLETE, "The upload changed while it was being received. Retry.",
                       details={"retry": True})
    won = db.execute(update(MediaUpload).where(
        MediaUpload.id == upload_id, MediaUpload.client_id == client_id, MediaUpload.status == "ISSUED",
        MediaUpload.snapshot_key.is_(None),
    ).values(status="RECEIVED", snapshot_key=snap, snapshot_size=copied, completed_at=func.now(),
             updated_at=func.now()).returning(MediaUpload.id)).scalar_one_or_none()
    if won is None:
        db.rollback()
        _best_effort_delete(storage, snap)  # another completion won: converge on its snapshot
        return upload_out(db, _load(db, ctx, upload_id))
    db.execute(pg_insert(MediaJob).values(client_id=client_id, upload_id=upload_id, kind="verify",
                                          max_attempts=s.media_job_max_attempts)
               .on_conflict_do_nothing(constraint="uq_media_jobs_upload_kind"))
    db.commit()
    _best_effort_delete(storage, staging)  # later PUTs cannot change the snapshot either way
    log.info("media upload received upload_id=%s bytes=%s", upload_id, copied)
    return upload_out(db, _load(db, ctx, upload_id))


def _reject_now(db: Session, ctx: ClientContext, upload_id: uuid.UUID, code: str) -> UploadOut:
    db.rollback()
    lock_client(db, ctx.client.id)
    close_upload(db, upload_id, to="REJECTED", code=code, from_statuses=("ISSUED",))
    db.commit()
    return upload_out(db, _load(db, ctx, upload_id))


# --------------------------------------------------------------------------------------------------
# local adapter: capability check for the streaming PUT (no session cookie involved)
# --------------------------------------------------------------------------------------------------
def authorize_put(db: Session, upload_id: uuid.UUID, exp: int | None, sig: str | None,
                  content_type: str | None, content_length: int | None) -> tuple[str, int]:
    """Returns (staging_key, max_bytes) or raises. Uniform 403 for any capability problem, so the
    endpoint is not an oracle for which upload IDs exist."""
    bad = AppError(403, ErrorCode.INVALID_SIGNATURE, "This upload link is invalid or has expired.")
    if exp is None or sig is None:
        raise bad
    up = db.execute(select(MediaUpload).where(MediaUpload.id == upload_id)).scalar_one_or_none()
    if up is None:
        raise bad
    if not signing.verify(sig, "PUT", up.id, up.staging_key, exp, content_type or "", up.declared_size):
        raise bad
    if clock.now().timestamp() > exp:
        raise AppError(403, ErrorCode.UPLOAD_EXPIRED, "This upload link has expired. Retry the upload.")
    if up.status != "ISSUED":
        raise AppError(409, ErrorCode.UPLOAD_NOT_OPEN, "This upload was already completed or closed; "
                       "its accepted bytes cannot be changed.")
    if content_length is not None and content_length > up.declared_size:
        raise AppError(413, ErrorCode.TOO_LARGE, "The body is larger than the declared size.")
    return up.staging_key, up.declared_size
