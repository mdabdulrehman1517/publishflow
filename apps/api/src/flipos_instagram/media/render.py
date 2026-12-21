"""Audio rendering in the media worker: mix company-supplied music into a video, or turn one image into a Reel.

Same rules as media/worker.py: a database-backed queue with leases, no transaction while FFmpeg runs, a result is
written only by the current lease holder. On top of that:
- inputs are VERIFIED assets of the render's own client, read by storage key. No URL or file name reaches FFmpeg;
- every number in the FFmpeg arguments comes from the validated ``config`` (integers with bounds), the demuxer is
  forced and only the ``file`` protocol is allowed. There is no shell and no user text in the arguments;
- the output is checked by the same inspection as an upload and becomes a NEW immutable asset. The source video,
  image and music file are never changed. A failed render has no output, so nothing can be attached or published.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.orm import Session

from ..db import get_sessionmaker
from ..models import MediaRender, PublishAuditLog, UploadAsset
from ..settings import get_settings
from . import probe
from . import storage as st
from .profiles import PROFILE_VERSION, VALIDATOR_VERSION

log = logging.getLogger("flipos.media.render")
REEL_W, REEL_H, REEL_FPS = 1080, 1920, 30
DEMUXER = {"video/mp4": "mov", "video/quicktime": "mov", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/mp4": "mov"}
LEASE_MARGIN_S = 180
ROTATE = {0: "", 90: "transpose=1,", 180: "hflip,vflip,", 270: "transpose=2,"}


class Failed(Exception):
    def __init__(self, code: str, *, temporary: bool = False) -> None:
        super().__init__(code)
        self.code, self.temporary = code, temporary


@dataclass
class Job:
    id: uuid.UUID
    client_id: uuid.UUID
    post_id: uuid.UUID
    kind: str
    config: dict
    source: UploadAsset
    audio: UploadAsset | None
    lease_token: uuid.UUID
    attempts: int
    max_attempts: int
    created_by: uuid.UUID


# A mono sound is copied to both sides at full level (the plain conversion would make it 3 dB quieter).
STEREO = "aresample=48000,aformat=sample_fmts=fltp|dblp:channel_layouts=mono|stereo,aeval=val(0)|val(1):c=stereo"


def _sec(ms: int) -> str:
    return f"{int(ms) / 1000:.3f}"


def _music_chain(cfg: dict, total_ms: int, label_in: str) -> str:
    """Trim, level and fade one music input, then pad with silence to the end of the video."""
    start, end = int(cfg["start_ms"]), int(cfg["end_ms"])
    span = min(end - start, total_ms)
    parts = [f"[{label_in}]atrim=start={_sec(start)}:end={_sec(start + span)}", "asetpts=PTS-STARTPTS",
             STEREO,
             f"volume={int(cfg['music_volume']) / 100:.2f}"]
    fade_in, fade_out = min(int(cfg["fade_in_ms"]), span), min(int(cfg["fade_out_ms"]), span)
    if fade_in:
        parts.append(f"afade=t=in:st=0:d={_sec(fade_in)}")
    if fade_out:
        parts.append(f"afade=t=out:st={_sec(span - fade_out)}:d={_sec(fade_out)}")
    return ",".join([*parts, "apad"]) + "[m]"


HEAD = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-y", "-filter_threads", "1",
        "-filter_complex_threads", "1"]
SAFE_IN = ["-threads", "1", "-protocol_whitelist", "file"]
TAIL = ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-map_metadata", "-1", "-sn", "-dn",
        "-use_editlist", "0", "-movflags", "+faststart", "-f", "mp4"]
LIMIT = "alimiter=limit=0.95:level=0[a]"


def video_argv(source: Path, source_type: str, has_sound: bool, duration_ms: int, music: Path | None,
               music_type: str | None, cfg: dict, out: Path) -> list[str]:
    """The picture is copied bit for bit; only the sound is rebuilt."""
    argv = [*HEAD, *SAFE_IN, "-f", DEMUXER[source_type], "-i", str(source)]
    keep = has_sound and not cfg["mute_original"] and int(cfg["original_volume"]) > 0
    chains, mix = [], []
    if keep:
        chains.append(f"[0:a:0]{STEREO},"
                      f"volume={int(cfg['original_volume']) / 100:.2f},apad[o]")
        mix.append("[o]")
    if music is not None:
        argv += [*SAFE_IN, "-f", DEMUXER[music_type or ""], "-i", str(music)]
        chains.append(_music_chain(cfg, duration_ms, "1:a:0"))
        mix.append("[m]")
    if len(mix) == 2:
        chains.append(f"[o][m]amix=inputs=2:duration=longest:normalize=0,{LIMIT}")
    elif mix:
        chains.append(f"{mix[0]}{LIMIT}")
    if chains:
        argv += ["-filter_complex", ";".join(chains)]
    argv += ["-map", "0:v:0", *(["-map", "[a]"] if mix else ["-an"])]
    return [*argv, "-c:v", "copy", "-t", _sec(duration_ms), *TAIL, str(out)]


def image_argv(source: Path, rotation: int, music: Path, music_type: str, cfg: dict, out: Path) -> list[str]:
    """A still image centred on a 9:16 canvas for exactly ``duration_ms``, with the selected music."""
    total = int(cfg["duration_ms"])
    picture = (f"[0:v:0]{ROTATE.get(rotation, '')}scale={REEL_W}:{REEL_H}:force_original_aspect_ratio=decrease,"
               f"pad={REEL_W}:{REEL_H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p,"
               f"loop=loop=-1:size=1:start=0,setpts=N/{REEL_FPS}/TB[v]")
    return [*HEAD, *SAFE_IN, "-noautorotate", "-framerate", str(REEL_FPS), "-f", "jpeg_pipe", "-i", str(source),
            *SAFE_IN, "-f", DEMUXER[music_type], "-i", str(music),
            "-filter_complex", f"{picture};{_music_chain(cfg, total, '1:a:0')};[m]{LIMIT}",
            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "20",
            "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(REEL_FPS), "-g", str(REEL_FPS * 2), "-threads", "1",
            "-t", _sec(total), *TAIL, str(out)]


# --------------------------------------------------------------------------------------------------
def claim(db: Session, owner: str) -> Job | None:
    s = get_settings()
    token = uuid.uuid4()
    row = db.execute(text("""
        UPDATE media_renders SET status = 'RUNNING', lease_owner = :owner, lease_token = :token,
               lease_expires_at = now() + make_interval(secs => :lease), attempts = attempts + 1, updated_at = now()
        WHERE id = (SELECT id FROM media_renders
                    WHERE (status = 'QUEUED' AND run_after <= now())
                       OR (status = 'RUNNING' AND lease_expires_at < now())
                    ORDER BY run_after, created_at FOR UPDATE SKIP LOCKED LIMIT 1)
        RETURNING id
    """), {"owner": owner[:80], "token": token,
           "lease": s.audio_render_timeout_seconds + LEASE_MARGIN_S}).scalar_one_or_none()
    if row is None:
        db.rollback()
        return None
    r = db.execute(select(MediaRender).where(MediaRender.id == row)
                   .execution_options(populate_existing=True)).scalar_one()
    if r.attempts > r.max_attempts:     # reclaimed after repeated crashes
        _close(db, r.id, token, "render_unavailable")
        db.commit()
        return None

    def asset(aid):
        return db.execute(select(UploadAsset).where(UploadAsset.id == aid, UploadAsset.client_id == r.client_id)
                          ).scalar_one() if aid else None
    job = Job(r.id, r.client_id, r.post_id, r.kind, dict(r.config), asset(r.source_asset_id), asset(r.audio_asset_id),
              token, r.attempts, r.max_attempts, r.created_by_user_id)
    db.expunge_all()                    # keep the loaded values usable after the commit
    db.commit()
    return job


def _close(db: Session, render_id: uuid.UUID, token: uuid.UUID, code: str) -> bool:
    return db.execute(update(MediaRender).where(MediaRender.id == render_id, MediaRender.status == "RUNNING",
                                                MediaRender.lease_token == token).values(
        status="FAILED", error_code=code[:48], finished_at=func.now(), updated_at=func.now(), lease_token=None,
        lease_expires_at=None, lease_owner=None).returning(MediaRender.id)).scalar_one_or_none() is not None


@contextlib.contextmanager
def _verified(storage: st.Storage, a: UploadAsset):
    """The exact verified bytes of a stored asset (digest checked again), or a clear failure."""
    if a.status != "READY":
        raise Failed("source_unavailable")
    try:
        with storage.materialize(a.storage_key, a.byte_size) as path:
            if st.sha256_file(path) != (a.sha256, a.byte_size):
                raise Failed("source_changed")
            yield path
    except (st.ObjectMissing, st.ObjectTooLarge):
        raise Failed("source_unavailable") from None
    except st.StorageError:
        raise Failed("storage_unavailable", temporary=True) from None


def render(job: Job, storage: st.Storage, work: Path) -> tuple[Path, dict]:
    """Run FFmpeg and verify what it produced. Returns the file and its measured metadata."""
    from .worker import TemporaryFailure, _inspect_video
    s = get_settings()
    out = work / "out.mp4"
    limits = probe.Limits(memory_mb=s.audio_render_memory_mb, cpu_seconds=s.audio_render_cpu_seconds,
                          max_output_bytes=s.media_max_video_bytes + 1024 * 1024, timeout=s.audio_render_timeout_seconds)
    with contextlib.ExitStack() as stack:
        src = stack.enter_context(_verified(storage, job.source))
        music = stack.enter_context(_verified(storage, job.audio)) if job.audio is not None else None
        music_type = job.audio.content_type if job.audio is not None else None
        if job.kind == "IMAGE_REEL":
            if music is None:
                raise Failed("audio_missing")
            expected = int(job.config["duration_ms"])
            argv = image_argv(src, job.source.rotation or 0, music, music_type or "", job.config, out)
        else:
            expected = int(job.source.duration_ms or 0)
            argv = video_argv(src, job.source.content_type, bool(job.source.audio_codec), expected, music, music_type,
                              job.config, out)
        res = probe.run(argv, limits=limits, cwd=work)
    if res.timed_out:
        raise Failed("render_timeout")
    if res.returncode != 0 or not out.exists():
        if probe.hit_resource_limit(res):
            raise Failed("render_resource_limit", temporary=True)
        raise Failed("render_failed")
    if os.path.getsize(out) > s.media_max_video_bytes:
        raise Failed("render_too_large")
    try:
        checked = _inspect_video(out, work)
    except TemporaryFailure:
        raise Failed("render_resource_limit", temporary=True) from None
    wants_sound = job.audio is not None or (bool(job.source.audio_codec) and not job.config["mute_original"]
                                            and int(job.config["original_volume"]) > 0)
    if checked.kind != "ready" or abs((checked.meta.get("duration_ms") or 0) - expected) > 700 \
            or (checked.meta.get("audio_codec") == "aac") != wants_sound:
        raise Failed("render_verification_failed")
    return out, checked.meta


def finalize(db: Session, job: Job, out: Path, meta: dict, storage: st.Storage) -> str:
    from .uploads import lock_client, usage_bytes
    s = get_settings()
    digest, size = st.sha256_file(out)
    asset_id = uuid.uuid4()
    key = st.asset_key(job.client_id, asset_id, "mp4")
    try:
        storage.put_file(out, key, "video/mp4")
    except st.StorageFull:
        raise Failed("storage_full") from None
    except st.StorageError:
        raise Failed("storage_unavailable", temporary=True) from None
    lock_client(db, job.client_id)
    ours = db.execute(select(MediaRender.id).where(MediaRender.id == job.id, MediaRender.status == "RUNNING",
                                                   MediaRender.lease_token == job.lease_token).with_for_update()
                      ).scalar_one_or_none()
    if ours is None or usage_bytes(db, job.client_id) + size > s.media_client_quota_bytes:
        db.rollback()
        storage.delete(key)
        if ours is None:
            return "stale"
        raise Failed("quota_exceeded")
    db.execute(insert(UploadAsset).values(
        id=asset_id, client_id=job.client_id, uploaded_by_user_id=job.created_by, kind="VIDEO", content_type="video/mp4",
        byte_size=size, sha256=digest, storage_key=key, upload_id=None, status="READY",
        display_filename="Image Reel with music.mp4" if job.kind == "IMAGE_REEL" else "Video with new audio.mp4",
        width=meta["width"], height=meta["height"], rotation=meta.get("rotation"), duration_ms=meta["duration_ms"],
        container=meta["container"], video_codec=meta["video_codec"], audio_codec=meta["audio_codec"],
        frame_rate_milli=meta["frame_rate_milli"], bit_rate=meta["bit_rate"], profile_version=PROFILE_VERSION,
        validator_version=VALIDATOR_VERSION, source_sha256=job.source.sha256,
        notes=["image_to_reel" if job.kind == "IMAGE_REEL" else "audio_mixed"]))
    db.execute(update(MediaRender).where(MediaRender.id == job.id).values(
        status="DONE", output_asset_id=asset_id, error_code=None, finished_at=func.now(), updated_at=func.now(),
        lease_token=None, lease_expires_at=None, lease_owner=None))
    db.execute(insert(PublishAuditLog).values(
        client_id=job.client_id, post_id=job.post_id, actor_type="SYSTEM", event_type="media.audio_rendered",
        details={"render_id": str(job.id), "asset_id": str(asset_id), "kind": job.kind}))
    db.commit()
    return "ready"


def _settle(db: Session, job: Job, e: Failed) -> str:
    db.rollback()
    if e.temporary and job.attempts < job.max_attempts:
        done = db.execute(update(MediaRender).where(
            MediaRender.id == job.id, MediaRender.status == "RUNNING", MediaRender.lease_token == job.lease_token).values(
            status="QUEUED", run_after=func.now() + text(f"interval '{min(60, 5 * 2 ** job.attempts)} seconds'"),
            error_code=e.code[:48], lease_token=None, lease_expires_at=None, lease_owner=None, updated_at=func.now())
            .returning(MediaRender.id)).scalar_one_or_none()
        db.commit()
        return "retry" if done else "stale"
    done = _close(db, job.id, job.lease_token, e.code)
    db.commit()
    return "failed" if done else "stale"


def process_one(owner: str, storage: st.Storage | None = None) -> str | None:
    """Claim and run one render. None when the queue is empty."""
    with get_sessionmaker()() as db:
        job = claim(db, owner)
        if job is None:
            return None
        root = Path(get_settings().media_scratch_dir)
        root.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=f"render-{job.id.hex[:8]}-", dir=root))
        try:
            storage = storage or st.get_storage()
            out, meta = render(job, storage, work)
            result = finalize(db, job, out, meta, storage)
        except Failed as e:
            result = _settle(db, job, e)
        except st.StorageError:
            result = _settle(db, job, Failed("storage_unavailable", temporary=True))
        except Exception as e:      # never log exception text (paths)
            log.error("render error id=%s error=%s", job.id, type(e).__name__)
            result = _settle(db, job, Failed("internal_error", temporary=True))
        finally:
            shutil.rmtree(work, ignore_errors=True)
    log.info("render id=%s kind=%s result=%s", job.id, job.kind, result)
    return result
