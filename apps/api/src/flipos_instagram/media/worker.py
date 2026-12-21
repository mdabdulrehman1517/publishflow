"""Media verification worker (database-backed queue; run by the ``media-worker`` Compose service).

    claim()     short transaction: pick one QUEUED job (or one whose lease expired), FOR UPDATE SKIP
                LOCKED, give it a fresh lease token and expiry, mark the upload VERIFYING. Commit.
    inspect()   NO database transaction: read the exact snapshot, hash it, sniff the real type, run the
                restricted parsers, optionally convert PNG -> JPEG into scratch.
    finalize()  short transaction: write the result ONLY if our lease token is still the job's token,
                the job is RUNNING and the upload is still VERIFYING. Otherwise we are stale: discard
                our derived output and change nothing.

Temporary problems (storage unreachable, worker error) are retried with backoff up to max_attempts;
invalid media is rejected permanently with a fixed code. A crash at any point leaves a job whose lease
expires and is reclaimed; derived files from a crashed attempt are uniquely named and are removed by
``flipos media-cleanup`` once unreferenced.
"""

from __future__ import annotations

import json
import logging
import shutil
import signal
import socket
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.orm import Session

from ..db import get_sessionmaker
from ..models import MediaJob, MediaUpload, PublishAuditLog, UploadAsset
from ..settings import get_settings
from . import probe, render
from . import storage as st
from .profiles import PROFILE_VERSION, VALIDATOR_VERSION

log = logging.getLogger("flipos.media.worker")
MAX_VIDEO_DURATION_MS = 300_000  # sanity bound for the integrity decode, above every profile maximum


class TemporaryFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Claimed:
    job_id: uuid.UUID
    upload_id: uuid.UUID
    client_id: uuid.UUID
    lease_token: uuid.UUID
    attempts: int
    max_attempts: int
    snapshot_key: str
    snapshot_size: int
    declared_type: str
    filename: str | None
    created_by: uuid.UUID


@dataclass
class Outcome:
    kind: str  # "ready" | "rejected"
    code: str | None = None
    detail: str | None = None  # safe hint stored with the job (e.g. "type_mismatch:image/png")
    meta: dict = field(default_factory=dict)
    derived: Path | None = None
    derived_type: str | None = None
    sha256: str | None = None
    size: int | None = None
    source_sha256: str | None = None


def owner_id() -> str:
    return f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


# --------------------------------------------------------------------------------------------------
def claim(db: Session, owner: str) -> Claimed | None:
    s = get_settings()
    token = uuid.uuid4()
    row = db.execute(text("""
        UPDATE media_jobs SET status = 'RUNNING', lease_owner = :owner, lease_token = :token,
               lease_expires_at = now() + make_interval(secs => :lease), attempts = attempts + 1,
               updated_at = now()
        WHERE id = (SELECT id FROM media_jobs
                    WHERE (status = 'QUEUED' AND run_after <= now())
                       OR (status = 'RUNNING' AND lease_expires_at < now())
                    ORDER BY run_after, created_at
                    FOR UPDATE SKIP LOCKED LIMIT 1)
        RETURNING id, upload_id, client_id, attempts, max_attempts
    """), {"owner": owner[:80], "token": token, "lease": s.media_job_lease_seconds}).first()
    if row is None:
        db.rollback()
        return None
    job_id, upload_id, client_id, attempts, max_attempts = row
    up = db.execute(select(MediaUpload).where(MediaUpload.id == upload_id).with_for_update()).scalar_one()
    if up.status not in ("RECEIVED", "VERIFYING"):  # cancelled meanwhile: nothing to verify
        db.execute(update(MediaJob).where(MediaJob.id == job_id).values(
            status="DONE", finished_at=func.now(), lease_token=None, lease_expires_at=None, lease_owner=None))
        db.commit()
        return None
    if attempts > max_attempts:  # reclaimed after repeated crashes: give up safely
        _fail(db, job_id, upload_id, "verification_unavailable")
        db.commit()
        return None
    up.status, up.updated_at = "VERIFYING", func.now()
    c = Claimed(job_id, upload_id, client_id, token, attempts, max_attempts, up.snapshot_key, up.snapshot_size,
                up.declared_content_type, up.display_filename, up.created_by_user_id)
    db.commit()
    return c


def _fail(db: Session, job_id: uuid.UUID, upload_id: uuid.UUID, code: str) -> None:
    from .uploads import close_upload

    db.execute(update(MediaJob).where(MediaJob.id == job_id).values(
        status="FAILED", finished_at=func.now(), last_error_code=code, lease_token=None, lease_expires_at=None,
        lease_owner=None, updated_at=func.now()))
    close_upload(db, upload_id, to="FAILED", code=code, from_statuses=("RECEIVED", "VERIFYING"))


# --------------------------------------------------------------------------------------------------
def _limits(*, output_bytes: int = 1024 * 1024) -> probe.Limits:
    s = get_settings()
    return probe.Limits(memory_mb=s.media_probe_memory_mb, cpu_seconds=s.media_probe_cpu_seconds,
                        max_output_bytes=output_bytes, timeout=s.media_probe_timeout_seconds)


def _rejected(code: str, detail: str | None = None) -> Outcome:
    return Outcome("rejected", code=code, detail=detail)


def inspect(job: Claimed, storage: st.Storage) -> Outcome:
    s = get_settings()
    scratch_root = Path(s.media_scratch_dir)
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"job-{job.job_id.hex[:8]}-", dir=scratch_root))
    keep: Path | None = None
    try:
        try:
            ctx = storage.materialize(job.snapshot_key, job.snapshot_size)
            src = ctx.__enter__()
        except st.ObjectMissing:
            return _rejected("snapshot_mismatch")
        except st.ObjectTooLarge:
            return _rejected("too_large")
        except st.StorageError as e:
            raise TemporaryFailure("storage_unavailable") from e
        try:
            digest, size = st.sha256_file(src)
            if size != job.snapshot_size:
                return _rejected("snapshot_mismatch")
            if size == 0:
                return _rejected("empty_file")
            with open(src, "rb") as f:
                head = f.read(32)
            actual = probe.sniff(head)
            declared = job.declared_type
            if actual is None or actual in ("image/gif", "image/webp", "image/heif"):
                return _rejected("unsupported_type", f"unsupported_type:{actual or 'unknown'}")
            declared_family = declared.split("/")[0]
            if declared == "audio/mp4" and actual == "video/mp4":
                actual = declared            # many M4A files carry a generic MP4 brand; the streams decide
            if actual.split("/")[0] != declared_family or (declared_family == "audio" and actual != declared) or (
                    declared_family == "image" and actual != declared):
                return _rejected("type_mismatch", f"type_mismatch:{actual}")
            out = (_inspect_image(src, work, actual) if declared_family == "image" else
                   _inspect_audio(src, work, actual) if declared_family == "audio" else _inspect_video(src, work))
            if out.kind == "ready":
                out.source_sha256 = digest
                if out.derived is None:
                    out.sha256, out.size = digest, size
                else:
                    keep = out.derived
            return out
        finally:
            ctx.__exit__(None, None, None)
    finally:
        for p in work.iterdir() if work.exists() else []:
            if keep is None or p != keep:
                p.unlink(missing_ok=True)
        if keep is None:
            shutil.rmtree(work, ignore_errors=True)


def _parse_json(res: probe.ProcResult) -> dict | None:
    try:
        return json.loads(res.stdout.decode() or "null")
    except (ValueError, UnicodeDecodeError):
        return None


def _inspect_image(src: Path, work: Path, actual: str) -> Outcome:
    s = get_settings()
    res = probe.run(probe.python_argv("image", str(src), str(s.media_max_pixels)), limits=_limits(), cwd=work)
    if res.timed_out:
        return _rejected("processing_timeout")
    data = _parse_json(res)
    if not data and probe.hit_resource_limit(res):
        raise TemporaryFailure("resource_limit")
    if not data:
        return _rejected("image_corrupt")
    if data.get("code") == "resource_limit":
        raise TemporaryFailure("resource_limit")
    if not data.get("ok"):
        return _rejected(data.get("code") or "image_corrupt")
    meta = {"kind": "IMAGE", "width": data["width"], "height": data["height"], "rotation": data["rotation"],
            "container": (data.get("format") or "").lower()[:40] or None, "notes": []}
    if actual == "image/png":
        dst = work / "converted.jpg"
        conv = probe.run(probe.python_argv("convert-png", str(src), str(dst), str(s.media_max_pixels)),
                         limits=_limits(output_bytes=max(s.media_max_image_bytes * 8, 64 * 1024 * 1024)), cwd=work)
        if conv.timed_out:
            return _rejected("processing_timeout")
        cdata = _parse_json(conv)
        if not cdata or not cdata.get("ok") or not dst.exists():
            return _rejected("image_corrupt")
        digest, size = st.sha256_file(dst)
        meta.update(width=cdata["width"], height=cdata["height"], rotation=0, container="jpeg",
                    notes=cdata.get("notes", []), converted_from="image/png")
        return Outcome("ready", meta=meta, derived=dst, derived_type="image/jpeg", sha256=digest, size=size)
    return Outcome("ready", meta=meta)


def _rotation(stream: dict) -> int:
    rot = 0.0
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            rot = float(sd["rotation"])
    if not rot and (stream.get("tags") or {}).get("rotate"):
        rot = -float(stream["tags"]["rotate"])
    return round(-rot) % 360  # degrees clockwise needed to display upright


def _fps_milli(rate: str | None) -> int | None:
    try:
        num, den = (rate or "0/0").split("/")
        return round(int(num) * 1000 / int(den)) if int(den) else None
    except (ValueError, ZeroDivisionError):
        return None


AUDIO_CONTAINERS = {"audio/mpeg": {"mp3"}, "audio/wav": {"wav"}, "audio/mp4": {"mp4", "m4a", "mov"}}
AUDIO_FILE_CODECS = {"audio/mpeg": ("mp3",), "audio/mp4": ("aac", "alac"),
                     "audio/wav": ("pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_u8")}
MIN_AUDIO_MS = 1_000


def _inspect_audio(src: Path, work: Path, actual: str) -> Outcome:
    """MP3, WAV or M4A for the music library: container, codec and duration as measured, then a full decode."""
    s = get_settings()
    res = probe.run(probe.ffprobe_argv(src), limits=_limits(), cwd=work)
    if res.timed_out:
        return _rejected("processing_timeout")
    if probe.hit_resource_limit(res):
        raise TemporaryFailure("resource_limit")
    data = _parse_json(res)
    if res.returncode != 0 or not isinstance(data, dict):
        return _rejected("audio_corrupt")
    fmt = data.get("format") or {}
    if not AUDIO_CONTAINERS[actual] & set((fmt.get("format_name") or "").split(",")):
        return _rejected("audio_container_unsupported")
    streams = data.get("streams") or []
    if any(x.get("codec_type") == "video" and not (x.get("disposition") or {}).get("attached_pic") for x in streams):
        return _rejected("audio_has_video")
    audio = next((x for x in streams if x.get("codec_type") == "audio"), None)
    if audio is None:
        return _rejected("no_audio_stream")
    if audio.get("codec_name") not in AUDIO_FILE_CODECS[actual]:
        return _rejected("audio_codec_unsupported")
    try:
        duration_ms = round(float(audio.get("duration") or fmt.get("duration")) * 1000)
    except (TypeError, ValueError):
        return _rejected("audio_duration_unknown")
    if duration_ms < MIN_AUDIO_MS:
        return _rejected("audio_too_short")
    if duration_ms > s.audio_max_duration_seconds * 1000:
        return _rejected("audio_too_long")
    full = probe.run(probe.ffmpeg_audio_integrity_argv(src), limits=_limits(), cwd=work)
    if full.timed_out:
        return _rejected("processing_timeout")
    if probe.hit_resource_limit(full):
        raise TemporaryFailure("resource_limit")
    decoded = [ln.split(b"=", 1)[1] for ln in full.stdout.splitlines() if ln.startswith(b"out_time_us=")]
    try:
        decoded_ms = int(decoded[-1]) / 1000 if decoded else 0
    except ValueError:
        decoded_ms = 0
    if full.returncode != 0 or full.stderr.strip() or decoded_ms < duration_ms * 0.95 - 100:
        return _rejected("audio_corrupt")       # undecodable, or shorter than its header says (truncated)
    try:
        bit_rate = int(fmt.get("bit_rate")) if fmt.get("bit_rate") else None
    except ValueError:
        bit_rate = None
    return Outcome("ready", meta={"kind": "AUDIO", "duration_ms": duration_ms, "container": actual.split("/")[1],
                                  "audio_codec": audio["codec_name"][:40], "bit_rate": bit_rate, "notes": []})


def _inspect_video(src: Path, work: Path) -> Outcome:
    s = get_settings()
    res = probe.run(probe.ffprobe_argv(src), limits=_limits(), cwd=work)
    if res.timed_out:
        return _rejected("processing_timeout")
    if probe.hit_resource_limit(res):
        raise TemporaryFailure("resource_limit")
    data = _parse_json(res)
    if res.returncode != 0 or not isinstance(data, dict):
        return _rejected("video_corrupt")
    fmt = data.get("format") or {}
    names = (fmt.get("format_name") or "").split(",")
    if not ({"mov", "mp4"} & set(names)):
        return _rejected("container_unsupported")
    streams = data.get("streams") or []
    video = next((x for x in streams if x.get("codec_type") == "video"
                  and not (x.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        return _rejected("no_video_stream")
    audio = next((x for x in streams if x.get("codec_type") == "audio"), None)
    w, h = int(video.get("width") or 0), int(video.get("height") or 0)
    if w < 1 or h < 1:
        return _rejected("dimensions_invalid")
    if w * h > s.media_max_pixels or max(w, h) > 8192:
        return _rejected("dimensions_too_large")
    try:
        duration_ms = round(float(fmt.get("duration") or video.get("duration")) * 1000)
    except (TypeError, ValueError):
        return _rejected("duration_unknown")
    if duration_ms <= 0:
        return _rejected("duration_unknown")
    if duration_ms > MAX_VIDEO_DURATION_MS:
        return _rejected("duration_exceeds_limit")
    integrity = probe.run(probe.ffmpeg_integrity_argv(src), limits=_limits(), cwd=work)
    if integrity.timed_out:
        return _rejected("processing_timeout")
    if probe.hit_resource_limit(integrity):
        raise TemporaryFailure("resource_limit")  # retried with backoff; never reported as corrupt media
    if integrity.returncode != 0 or integrity.stderr.strip():
        return _rejected("video_corrupt")
    rotation = _rotation(video)
    nw, nh = (h, w) if rotation in (90, 270) else (w, h)
    try:
        bit_rate = int(fmt.get("bit_rate")) if fmt.get("bit_rate") else None
    except ValueError:
        bit_rate = None
    meta = {"kind": "VIDEO", "width": nw, "height": nh, "rotation": rotation, "duration_ms": duration_ms,
            "container": "mp4" if "mp4" in names else "mov", "video_codec": (video.get("codec_name") or "")[:40],
            "audio_codec": (audio.get("codec_name") or "")[:40] if audio else None,
            "frame_rate_milli": _fps_milli(video.get("avg_frame_rate")), "bit_rate": bit_rate, "notes": []}
    return Outcome("ready", meta=meta)


# --------------------------------------------------------------------------------------------------
def _lease_is_ours(db: Session, job: Claimed) -> bool:
    row = db.execute(select(MediaJob.status, MediaJob.lease_token).where(MediaJob.id == job.job_id)
                     .with_for_update()).first()
    up = db.execute(select(MediaUpload.status, MediaUpload.asset_id).where(MediaUpload.id == job.upload_id)
                    .with_for_update()).first()
    return bool(row and up and row[0] == "RUNNING" and row[1] == job.lease_token
                and up[0] == "VERIFYING" and up[1] is None)


def _audit(db: Session, job: Claimed, event: str, details: dict) -> None:
    db.execute(insert(PublishAuditLog).values(client_id=job.client_id, actor_type="SYSTEM", event_type=event,
                                              details=details))


def finalize(db: Session, job: Claimed, out: Outcome, storage: st.Storage) -> str:
    """Returns "ready", "rejected" or "stale"."""
    from .uploads import close_upload

    if out.kind == "ready":
        asset_id = uuid.uuid4()
        if out.derived is not None:
            key = st.asset_key(job.client_id, asset_id, "jpg")
            try:
                storage.put_file(out.derived, key, out.derived_type or "image/jpeg")
            except st.StorageError as e:
                raise TemporaryFailure("storage_unavailable") from e
            finally:
                shutil.rmtree(out.derived.parent, ignore_errors=True)
            content_type = out.derived_type or "image/jpeg"
        else:
            key = job.snapshot_key  # the verified snapshot itself becomes the asset's bytes
            content_type = job.declared_type if job.declared_type != "video/quicktime" else "video/quicktime"
        if not _lease_is_ours(db, job):
            db.rollback()
            if out.derived is not None:
                storage.delete(key)  # never promote an orphan from a stale attempt
            return "stale"
        m = out.meta
        db.execute(insert(UploadAsset).values(
            id=asset_id, client_id=job.client_id, uploaded_by_user_id=job.created_by, kind=m["kind"],
            content_type=content_type, byte_size=out.size, sha256=out.sha256, storage_key=key,
            upload_id=job.upload_id, status="READY", display_filename=job.filename, width=m.get("width"),
            height=m.get("height"), rotation=m.get("rotation"), duration_ms=m.get("duration_ms"),
            container=m.get("container"), video_codec=m.get("video_codec"), audio_codec=m.get("audio_codec"),
            frame_rate_milli=m.get("frame_rate_milli"), bit_rate=m.get("bit_rate"),
            profile_version=PROFILE_VERSION, validator_version=VALIDATOR_VERSION,
            converted_from=m.get("converted_from"), source_sha256=out.source_sha256, notes=m.get("notes", [])))
        db.execute(update(MediaUpload).where(MediaUpload.id == job.upload_id).values(
            status="READY", asset_id=asset_id, finished_at=func.now(), updated_at=func.now(),
            quota_released_at=func.coalesce(MediaUpload.quota_released_at, func.now())))
        db.execute(update(MediaJob).where(MediaJob.id == job.job_id).values(
            status="DONE", finished_at=func.now(), lease_token=None, lease_expires_at=None, lease_owner=None,
            updated_at=func.now()))
        _audit(db, job, "media.asset_verified", {"upload_id": str(job.upload_id), "asset_id": str(asset_id),
                                                 "kind": m["kind"], "converted_from": m.get("converted_from")})
        db.commit()
        if out.derived is not None:
            storage.delete(job.snapshot_key)  # the asset holds the converted bytes; source digest is kept
        log.info("media asset ready upload_id=%s asset_id=%s kind=%s", job.upload_id, asset_id, m["kind"])
        return "ready"

    if not _lease_is_ours(db, job):
        db.rollback()
        return "stale"
    close_upload(db, job.upload_id, to="REJECTED", code=out.code, from_statuses=("VERIFYING",))
    db.execute(update(MediaJob).where(MediaJob.id == job.job_id).values(
        status="DONE", finished_at=func.now(), last_error_code=(out.detail or out.code or "")[:48],
        lease_token=None, lease_expires_at=None, lease_owner=None, updated_at=func.now()))
    _audit(db, job, "media.upload_rejected", {"upload_id": str(job.upload_id), "code": out.code})
    db.commit()
    storage.delete(job.snapshot_key)  # rejected bytes are not retained
    log.info("media upload rejected upload_id=%s code=%s", job.upload_id, out.code)
    return "rejected"


def retry_later(db: Session, job: Claimed, code: str) -> str:
    if not _lease_is_ours(db, job):
        db.rollback()
        return "stale"
    if job.attempts >= job.max_attempts:
        _fail(db, job.job_id, job.upload_id, "verification_unavailable")
        db.commit()
        return "failed"
    backoff = min(60, 2 ** job.attempts)
    db.execute(update(MediaJob).where(MediaJob.id == job.job_id).values(
        status="QUEUED", run_after=func.now() + text(f"interval '{int(backoff)} seconds'"), last_error_code=code[:48],
        lease_token=None, lease_expires_at=None, lease_owner=None, updated_at=func.now()))
    db.execute(update(MediaUpload).where(MediaUpload.id == job.upload_id).values(status="RECEIVED",
                                                                                updated_at=func.now()))
    db.commit()
    return "retry"


def process_one(owner: str | None = None, storage: st.Storage | None = None) -> str | None:
    """Claim and process one job. Returns the result, or None when the queue is empty."""
    owner = owner or owner_id()
    with get_sessionmaker()() as db:
        job = claim(db, owner)
        if job is None:
            return None
        try:
            storage = storage or st.get_storage()
            out = inspect(job, storage)
            return finalize(db, job, out, storage)
        except TemporaryFailure as e:
            db.rollback()
            log.warning("media job temporary failure upload_id=%s code=%s", job.upload_id, e.code)
            return retry_later(db, job, e.code)
        except st.StorageError:
            db.rollback()
            return retry_later(db, job, "storage_unavailable")
        except Exception as e:  # never log exception text: it may contain paths or provider detail
            db.rollback()
            log.error("media job error upload_id=%s error=%s", job.upload_id, type(e).__name__)
            return retry_later(db, job, "internal_error")


def run_forever(stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    s = get_settings()

    def _term(*_):
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _term)
    owner = owner_id()
    log.info("media worker started owner=%s", owner)
    while not stop.is_set():
        try:
            result = process_one(owner)
            if result is None:      # uploads first, then audio renders
                result = render.process_one(owner)
        except Exception as e:  # database down etc.: back off, never crash-loop
            log.error("media worker loop error=%s", type(e).__name__)
            result = None
            stop.wait(5)
        if result is None:
            stop.wait(s.media_worker_poll_seconds)
    log.info("media worker stopped")
