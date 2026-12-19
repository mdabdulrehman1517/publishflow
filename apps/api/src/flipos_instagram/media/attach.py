"""Resolve and validate the ordered media of a draft revision.

Called inside the draft write transaction AFTER taking the per-client media lock, so cleanup cannot
purge an asset between this check and the commit (T3-18). Any problem raises before anything is
written, so a draft is never partially edited.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import AppError, ErrorCode, FieldError
from ..models import PostMediaItem, UploadAsset
from ..schemas import DraftMediaOut, MediaCheckOut, MediaIssueOut
from .profiles import AssetMeta, Composition, check_item, compose, rules


def meta_of(a: UploadAsset) -> AssetMeta:
    return AssetMeta(kind=a.kind, width=a.width or 0, height=a.height or 0, duration_ms=a.duration_ms,
                     frame_rate_milli=a.frame_rate_milli, video_codec=a.video_codec, audio_codec=a.audio_codec)


def compatibility(a: UploadAsset) -> dict[str, list[MediaIssueOut]]:
    m = meta_of(a)
    return {fmt: [MediaIssueOut(**i.as_dict()) for i in check_item(fmt, m)] for fmt in rules()}


def check_out(c: Composition) -> MediaCheckOut:
    return MediaCheckOut(state=c.state, issues=[MediaIssueOut(**i.as_dict()) for i in c.issues],  # type: ignore[arg-type]
                         notes=[MediaIssueOut(**i.as_dict()) for i in c.notes])


def resolve(db: Session, client_id: uuid.UUID, fmt: str | None, ids: list[uuid.UUID]) -> list[UploadAsset]:
    """Return the assets in order, or raise 422 naming every bad position. Foreign IDs are reported
    exactly like unknown ones (no cross-client existence oracle)."""
    fields: list[FieldError] = []
    seen: set[uuid.UUID] = set()
    for i, aid in enumerate(ids):
        if aid in seen:
            fields.append(FieldError(path=f"body.media[{i}]", code="duplicate_asset",
                                     message="The same asset is attached twice."))
        seen.add(aid)
    rows = {a.id: a for a in db.execute(
        select(UploadAsset).where(UploadAsset.id.in_(ids), UploadAsset.client_id == client_id)
        .with_for_update(read=True)  # FOR SHARE: blocks a concurrent purge of these rows until commit
    ).scalars()} if ids else {}
    ordered: list[UploadAsset] = []
    for i, aid in enumerate(ids):
        a = rows.get(aid)
        if a is None:
            fields.append(FieldError(path=f"body.media[{i}]", code="asset_unavailable",
                                     message="This asset does not exist for this client."))
        elif a.status != "READY" or a.width is None:
            fields.append(FieldError(path=f"body.media[{i}]", code="asset_not_ready",
                                     message="This asset is not a verified, available asset."))
        else:
            ordered.append(a)
    if fields:
        raise AppError(422, ErrorCode.ASSET_UNAVAILABLE, "Some media cannot be attached. Nothing was changed.",
                       fields=fields)
    comp = compose(fmt, [meta_of(a) for a in ordered])
    if comp.state == "invalid":
        raise AppError(422, ErrorCode.MEDIA_INVALID, "The media does not fit this post format. Nothing was changed.",
                       fields=[FieldError(path=i.field if i.field.startswith("format") else f"body.{i.field}",
                                          code=i.code, message=f"{i.message} {i.suggestion}") for i in comp.issues],
                       details={"issues": [i.as_dict() for i in comp.issues]})
    return ordered


def items_for_revision(db: Session, client_id: uuid.UUID, revision_id: uuid.UUID) -> list[tuple[int, UploadAsset]]:
    rows = db.execute(
        select(PostMediaItem.position, UploadAsset)
        .join(UploadAsset, (UploadAsset.id == PostMediaItem.asset_id) & (UploadAsset.client_id == PostMediaItem.client_id))
        .where(PostMediaItem.revision_id == revision_id, PostMediaItem.client_id == client_id)
        .order_by(PostMediaItem.position)
    ).all()
    return [(p, a) for p, a in rows]


def media_out(items: list[tuple[int, UploadAsset]]) -> list[DraftMediaOut]:
    return [DraftMediaOut(position=p, asset_id=a.id, status=a.status, kind=a.kind, content_type=a.content_type,
                          byte_size=a.byte_size, width=a.width, height=a.height, rotation=a.rotation,
                          duration_ms=a.duration_ms, converted_from=a.converted_from,
                          display_filename=a.display_filename) for p, a in items]


def evaluate(fmt: str | None, items: list[tuple[int, UploadAsset]]) -> MediaCheckOut:
    usable = [a for _, a in items if a.status == "READY" and a.width is not None]
    comp = compose(fmt, [meta_of(a) for a in usable])
    out = check_out(comp)
    if len(usable) != len(items):  # bytes purged by retention: the revision is history, not publishable
        out.state = "invalid"
        out.issues.append(MediaIssueOut(code="asset_purged", message="Some media in this revision is no longer "
                                        "stored.", suggestion="Attach the media again."))
    return out
