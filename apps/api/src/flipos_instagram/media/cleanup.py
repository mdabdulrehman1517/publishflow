"""Media cleanup (``flipos media-cleanup``). Dry-run by default; ``--apply`` makes changes.

Scopes, each with the grace period (MEDIA_CLEANUP_GRACE_HOURS, default 24 h):
  uploads    ISSUED uploads past expiry (+ completion grace) become EXPIRED; reservation released once.
  staging    staging objects (and interrupted ``.part-`` files) whose upload is no longer ISSUED.
  snapshots  snapshot / derived objects referenced by no upload and no asset (crash leftovers, losing
             concurrent completions, stale workers).
  orphans    READY assets referenced by NO revision, created before the grace period.
  cancelled  READY assets referenced ONLY by revisions of posts cancelled longer ago than
             MEDIA_CANCELLED_RETENTION_DAYS (default 30). A shared asset with any other reference is kept.

Purging keeps the asset row as a tombstone (status PURGED): immutable revisions still reference it.
Each purge decision is rechecked inside a transaction holding the per-client media lock that draft
attachment also takes, so cleanup and attachment serialize (T3-18). Bytes are deleted only after the
tombstone commits; a crash in between leaves an unreferenced object for the next run.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import exists, func, insert, select, update
from sqlalchemy.orm import Session

from ..models import (
    AudioTrack,
    ImportPreview,
    ImportPreviewAsset,
    MediaJob,
    MediaRender,
    MediaUpload,
    PostMediaItem,
    PostRevision,
    PublishAuditLog,
    ScheduledPost,
    UploadAsset,
)
from ..settings import get_settings
from . import clock
from . import storage as st
from .uploads import close_upload, lock_client

log = logging.getLogger("flipos.media.cleanup")
SCOPES = ("uploads", "staging", "snapshots", "orphans", "cancelled")


@dataclass
class Report:
    dry_run: bool
    expired_uploads: list[str] = field(default_factory=list)
    staging_deleted: int = 0
    stray_deleted: int = 0
    snapshots_deleted: int = 0
    orphan_assets_purged: list[str] = field(default_factory=list)
    cancelled_assets_purged: list[str] = field(default_factory=list)
    kept_referenced: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        mode = "DRY RUN (nothing changed; add --apply)" if self.dry_run else "APPLIED"
        return [
            f"media-cleanup: {mode}",
            f"  uploads expired:            {len(self.expired_uploads)}",
            f"  staging objects deleted:    {self.staging_deleted}",
            f"  interrupted parts deleted:  {self.stray_deleted}",
            f"  unreferenced snapshots:     {self.snapshots_deleted}",
            f"  orphan assets purged:       {len(self.orphan_assets_purged)} {self.orphan_assets_purged}",
            f"  cancelled-only purged:      {len(self.cancelled_assets_purged)} {self.cancelled_assets_purged}",
            f"  kept (still referenced):    {len(self.kept_referenced)} {self.kept_referenced}",
        ]


def _referenced_keys(db: Session) -> set[str]:
    keys = set(db.execute(select(MediaUpload.snapshot_key).where(MediaUpload.snapshot_key.is_not(None))).scalars())
    keys |= set(db.execute(select(UploadAsset.storage_key)).scalars())
    return keys


def _client_filter(q, col, client_id: uuid.UUID | None):
    return q.where(col == client_id) if client_id else q


def _is_referenced(db: Session, asset: UploadAsset, *, cancelled_before=None) -> bool:
    """Any revision reference keeps the asset, except (when cancelled_before is given) revisions of posts
    cancelled before that time."""
    q = (select(PostMediaItem.id).join(PostRevision, (PostRevision.id == PostMediaItem.revision_id)
                                       & (PostRevision.client_id == PostMediaItem.client_id))
         .join(ScheduledPost, (ScheduledPost.id == PostRevision.post_id) & (ScheduledPost.client_id == PostRevision.client_id))
         .where(PostMediaItem.asset_id == asset.id, PostMediaItem.client_id == asset.client_id))
    if cancelled_before is not None:
        q = q.where(~((ScheduledPost.status == "CANCELLED") & (ScheduledPost.cancelled_at < cancelled_before)))
    # An import under review (open, unexpired by DATABASE time) also holds its assets (Prompt 4, T4-19).
    held = (select(ImportPreviewAsset.asset_id)
            .join(ImportPreview, (ImportPreview.id == ImportPreviewAsset.preview_id)
                  & (ImportPreview.client_id == ImportPreviewAsset.client_id))
            .where(ImportPreviewAsset.asset_id == asset.id, ImportPreviewAsset.client_id == asset.client_id,
                   ImportPreview.status == "OPEN", ImportPreview.expires_at > func.now()))
    # Music in the library, and files that an unfinished audio render still reads.
    library = select(AudioTrack.id).where(AudioTrack.asset_id == asset.id, AudioTrack.client_id == asset.client_id,
                                          AudioTrack.archived_at.is_(None))
    rendering = select(MediaRender.id).where(
        MediaRender.client_id == asset.client_id, MediaRender.status.in_(("QUEUED", "RUNNING")),
        (MediaRender.source_asset_id == asset.id) | (MediaRender.audio_asset_id == asset.id))
    return db.execute(select(exists(q) | exists(held) | exists(library) | exists(rendering))).scalar_one()


def _purge(db: Session, storage: st.Storage, asset_id: uuid.UUID, *, cancelled_before, dry_run: bool,
           report: Report, bucket: list[str]) -> None:
    a = db.execute(select(UploadAsset).where(UploadAsset.id == asset_id)).scalar_one()
    lock_client(db, a.client_id)  # same lock as draft attachment
    a = db.execute(select(UploadAsset).where(UploadAsset.id == asset_id).with_for_update()).scalar_one()
    if a.status != "READY" or _is_referenced(db, a, cancelled_before=cancelled_before):
        report.kept_referenced.append(str(a.id))
        db.rollback()
        return
    bucket.append(str(a.id))
    if dry_run:
        db.rollback()
        return
    key = a.storage_key
    db.execute(update(UploadAsset).where(UploadAsset.id == a.id).values(status="PURGED", purged_at=func.now()))
    db.execute(insert(PublishAuditLog).values(client_id=a.client_id, actor_type="SYSTEM",
                                              event_type="media.asset_purged",
                                              details={"asset_id": str(a.id), "reason": "retention"}))
    db.commit()
    storage.delete(key)


def run(db: Session, storage: st.Storage, *, dry_run: bool = True, scopes: tuple[str, ...] = SCOPES,
        client_id: uuid.UUID | None = None, grace_hours: float | None = None,
        retention_days: float | None = None) -> Report:
    s = get_settings()
    now = clock.now()
    grace = timedelta(hours=s.media_cleanup_grace_hours if grace_hours is None else grace_hours)
    cutoff = now - grace
    cancelled_before = now - timedelta(days=s.media_cancelled_retention_days if retention_days is None
                                       else retention_days)
    report = Report(dry_run=dry_run)

    if "uploads" in scopes:
        late = now - timedelta(seconds=s.media_complete_grace_seconds)
        q = _client_filter(select(MediaUpload.id, MediaUpload.client_id).where(
            MediaUpload.status == "ISSUED", MediaUpload.expires_at < late), MediaUpload.client_id, client_id)
        for uid, cid in db.execute(q).all():
            report.expired_uploads.append(str(uid))
            if not dry_run:
                lock_client(db, cid)
                close_upload(db, uid, to="EXPIRED", code="expired", from_statuses=("ISSUED",))
                db.commit()
        db.rollback()

    prefix_client = f"/{client_id}" if client_id else ""
    if "staging" in scopes:
        open_staging = set(db.execute(select(MediaUpload.staging_key).where(MediaUpload.status == "ISSUED")).scalars())
        for obj in storage.iter_objects(f"staging{prefix_client}"):
            if obj.modified > cutoff.timestamp():
                continue
            if not st.KEY_RE.match(obj.key):  # interrupted transfer left a .part- file
                if isinstance(storage, st.LocalStorage) and _remove_stray(storage, obj.key, dry_run):
                    report.stray_deleted += 1
                continue
            if obj.key in open_staging:
                continue
            report.staging_deleted += 1
            if not dry_run:
                storage.delete(obj.key)

    if "snapshots" in scopes:
        referenced = _referenced_keys(db)
        running = set(db.execute(select(MediaUpload.id).join(MediaJob, MediaJob.upload_id == MediaUpload.id)
                                 .where(MediaJob.status == "RUNNING", MediaJob.lease_expires_at > func.now())).scalars())
        db.rollback()
        for prefix in (f"snapshots{prefix_client}", f"assets{prefix_client}"):
            for obj in storage.iter_objects(prefix):
                if obj.modified > cutoff.timestamp():
                    continue
                if not st.KEY_RE.match(obj.key):
                    if isinstance(storage, st.LocalStorage) and _remove_stray(storage, obj.key, dry_run):
                        report.stray_deleted += 1
                    continue
                if obj.key in referenced:
                    continue
                if obj.key.startswith("snapshots/") and _upload_of(obj.key) in running:
                    continue  # an active lease may still be using it
                report.snapshots_deleted += 1
                if not dry_run:
                    storage.delete(obj.key)

    if "orphans" in scopes:
        q = _client_filter(select(UploadAsset.id).where(
            UploadAsset.status == "READY", UploadAsset.created_at < cutoff,
            ~exists(select(PostMediaItem.id).where(PostMediaItem.asset_id == UploadAsset.id))),
            UploadAsset.client_id, client_id)
        for aid in db.execute(q).scalars().all():
            _purge(db, storage, aid, cancelled_before=None, dry_run=dry_run, report=report,
                   bucket=report.orphan_assets_purged)

    if "cancelled" in scopes:
        q = _client_filter(select(UploadAsset.id).where(
            UploadAsset.status == "READY",
            exists(select(PostMediaItem.id).where(PostMediaItem.asset_id == UploadAsset.id))),
            UploadAsset.client_id, client_id)
        for aid in db.execute(q).scalars().all():
            a = db.execute(select(UploadAsset).where(UploadAsset.id == aid)).scalar_one()
            if _is_referenced(db, a, cancelled_before=cancelled_before):
                continue  # still used by a live (or recently cancelled) post
            _purge(db, storage, aid, cancelled_before=cancelled_before, dry_run=dry_run, report=report,
                   bucket=report.cancelled_assets_purged)
    db.rollback()
    return report


def _upload_of(key: str) -> uuid.UUID | None:
    parts = key.split("/")
    try:
        return uuid.UUID(parts[2])
    except (IndexError, ValueError):
        return None


def _remove_stray(storage: st.LocalStorage, key: str, dry_run: bool) -> bool:
    name = key.rsplit("/", 1)[-1]
    if not (name.startswith(".part-") or name.endswith(".tmp")):
        return False
    p = (storage.root / key).resolve()
    if storage.root.resolve() not in p.parents:
        return False
    if not dry_run:
        p.unlink(missing_ok=True)
    return True
