"""Media routes (Prompt 3). See docs/instagram/media.md for request shapes and error codes.

Client-scoped (session cookie + membership; CSRF/Origin/rate limit on mutations; other clients get 404):
    GET  /api/clients/{client_id}/media/capabilities
    POST /api/clients/{client_id}/media/uploads                     presign: reserve quota, return PUT
    GET  /api/clients/{client_id}/media/uploads/{upload_id}         status (asset only once READY)
    POST /api/clients/{client_id}/media/uploads/{upload_id}/complete
    POST /api/clients/{client_id}/media/uploads/{upload_id}/cancel
    POST /api/clients/{client_id}/media/uploads/{upload_id}/retry   new generation after expiry/failure
    GET  /api/clients/{client_id}/assets/{asset_id}                 verified metadata
    GET  /api/clients/{client_id}/assets/{asset_id}/preview         READY bytes, Range supported

Capability routes (LOCAL storage only; no cookie, no session; HMAC-signed, expiring, one object):
    PUT  /api/media/uploads/{upload_id}/content                      bounded streaming write to staging
         (capability in headers X-Upload-Expires / X-Upload-Signature, never in the URL)
    GET  /api/media/delivery/{asset_id}?exp=&sig=                   time-limited read (delivery contract)
"""

from __future__ import annotations

import contextlib
import errno
import re
import uuid

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..db import get_sessionmaker
from ..errors import AppError, ErrorCode, err, not_found
from ..media import clock, profiles, signing
from ..media import storage as st
from ..media import uploads as svc
from ..models import UploadAsset
from ..schemas import AssetOut, UploadOut, UploadRequestIn
from ..settings import get_settings

client_router = APIRouter(prefix="/clients/{client_id}/media", tags=["media"])
asset_router = APIRouter(prefix="/clients/{client_id}/assets", tags=["media"])
public_router = APIRouter(prefix="/media", tags=["media capability"])

MAX_RANGE_BYTES = 8 * 1024 * 1024  # one ranged response never exceeds this (bounded seeking)
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


@client_router.get("/capabilities", responses=err(401, 403, 404))
def capabilities(ctx: ClientDep):
    """Validation profiles and limits the web client checks against (same numbers as the server)."""
    ctx.require("asset.read")
    s = get_settings()
    backend, state = st.storage_status()
    return {**profiles.capabilities(), "storage_backend": backend, "uploads_enabled": state == "ok",
            "upload_ttl_seconds": s.media_upload_ttl_seconds, "client_quota_bytes": s.media_client_quota_bytes,
            "live_publishing_enabled": s.live_publishing_enabled}


@client_router.post("/uploads", response_model=UploadOut, status_code=201,
                    responses=err(401, 403, 404, 409, 422, 429, 503, 507))
def presign(body: UploadRequestIn, ctx: ClientMutationDep, db: DbDep):
    """Validate the declaration, reserve quota atomically and return a short-lived PUT capability."""
    return svc.presign(db, ctx, body)


@client_router.get("/uploads/{upload_id}", response_model=UploadOut, responses=err(401, 403, 404))
def upload_status(upload_id: uuid.UUID, ctx: ClientDep, db: DbDep):
    return svc.status(db, ctx, upload_id)


@client_router.post("/uploads/{upload_id}/complete", response_model=UploadOut,
                    responses=err(401, 403, 404, 409, 422, 429, 503, 507))
def complete(upload_id: uuid.UUID, ctx: ClientMutationDep, db: DbDep):
    """Snapshot the received bytes and queue verification once. Replays return the same result."""
    return svc.complete(db, ctx, upload_id)


@client_router.post("/uploads/{upload_id}/cancel", response_model=UploadOut, responses=err(401, 403, 404, 429))
def cancel(upload_id: uuid.UUID, ctx: ClientMutationDep, db: DbDep):
    return svc.cancel(db, ctx, upload_id)


@client_router.post("/uploads/{upload_id}/retry", response_model=UploadOut, status_code=201,
                    responses=err(401, 403, 404, 409, 429, 503))
def retry(upload_id: uuid.UUID, ctx: ClientMutationDep, db: DbDep):
    return svc.retry(db, ctx, upload_id)


@asset_router.get("/{asset_id}", response_model=AssetOut, responses=err(401, 403, 404, 422))
def asset_metadata(asset_id: uuid.UUID, ctx: ClientDep, db: DbDep):
    ctx.require("asset.read")
    a = db.execute(select(UploadAsset).where(UploadAsset.id == asset_id, UploadAsset.client_id == ctx.client.id)
                   ).scalar_one_or_none()
    if a is None:
        raise not_found("Asset")
    return svc.asset_out(a)


def _parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Single byte range -> (start, end) inclusive, capped at MAX_RANGE_BYTES. None = whole object."""
    if not header:
        return None
    m = _RANGE.match(header.strip())
    if not m or (m.group(1) == "" and m.group(2) == ""):
        raise AppError(416, ErrorCode.RANGE_NOT_SATISFIABLE, "Unsupported or invalid range.",
                       headers={"Content-Range": f"bytes */{size}"})
    if m.group(1) == "":
        start, end = max(0, size - int(m.group(2))), size - 1
    else:
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
    end = min(end, size - 1, start + MAX_RANGE_BYTES - 1)
    if start >= size or end < start:
        raise AppError(416, ErrorCode.RANGE_NOT_SATISFIABLE, "Range not satisfiable.",
                       headers={"Content-Range": f"bytes */{size}"})
    return start, end


def _serve(asset: UploadAsset, range_header: str | None, cache: str) -> StreamingResponse:
    try:
        storage = st.get_storage()
    except st.StorageError as e:
        raise svc._storage_error(e) from None
    size = asset.byte_size
    rng = _parse_range(range_header, size)
    start, end = rng if rng else (0, size - 1)
    try:
        body = storage.open_range(asset.storage_key, start, end)
    except st.ObjectMissing:
        raise not_found("Asset") from None
    except st.StorageError as e:
        raise svc._storage_error(e) from None
    headers = {
        "Content-Length": str(end - start + 1), "Accept-Ranges": "bytes", "Cache-Control": cache,
        "ETag": f'"{asset.sha256}"', "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Cross-Origin-Resource-Policy": "same-origin",
    }
    if rng:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(body, status_code=206 if rng else 200, media_type=asset.content_type, headers=headers)


@asset_router.get("/{asset_id}/preview", responses={**err(401, 403, 404, 416, 503),
                                                     200: {"description": "Verified bytes"},
                                                     206: {"description": "Byte range"}})
def preview(asset_id: uuid.UUID, ctx: ClientDep, db: DbDep, request: Request):
    """Only READY assets, only to members of the owning client; authorization happens before any byte."""
    ctx.require("asset.read")
    a = db.execute(select(UploadAsset).where(UploadAsset.id == asset_id, UploadAsset.client_id == ctx.client.id,
                                             UploadAsset.status == "READY")).scalar_one_or_none()
    if a is None:
        raise not_found("Asset")
    db.close()
    return _serve(a, request.headers.get("range"), "private, max-age=300")


# --------------------------------------------------------------------------------------------------
# capability routes (local adapter only)
# --------------------------------------------------------------------------------------------------
def _local_only() -> st.LocalStorage:
    if get_settings().storage_backend != "local":
        raise not_found()
    try:
        storage = st.get_storage()
    except st.StorageError as e:
        raise svc._storage_error(e) from None
    if not isinstance(storage, st.LocalStorage):
        raise not_found()
    return storage


@public_router.put("/uploads/{upload_id}/content", responses=err(400, 403, 404, 409, 413, 503, 507))
async def put_content(upload_id: uuid.UUID, request: Request):
    """Bounded streaming write of the browser's bytes to the upload's staging object. Never buffers the
    whole body; stops at the declared size. Reusable until expiry; refused once completed."""
    storage = _local_only()
    raw_exp = request.headers.get(st.UPLOAD_EXPIRES_HEADER, "")
    exp = int(raw_exp) if raw_exp.isdigit() else None
    sig = request.headers.get(st.UPLOAD_SIGNATURE_HEADER)
    content_type = request.headers.get("content-type")
    raw_len = request.headers.get("content-length")
    content_length = int(raw_len) if raw_len and raw_len.isdigit() else None

    def _authorize():
        with get_sessionmaker()() as db:
            return svc.authorize_put(db, upload_id, exp, sig, content_type, content_length)

    key, max_bytes = await run_in_threadpool(_authorize)
    tmp = storage.receive_file(key)
    total, committed = 0, False
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                total += len(chunk)
                if total > max_bytes:
                    raise AppError(413, ErrorCode.TOO_LARGE, "The body is larger than the declared size. "
                                   "Nothing was kept.")
                f.write(chunk)
        if content_length is not None and total != content_length:
            raise AppError(400, ErrorCode.UPLOAD_INCOMPLETE, "The transfer ended early. Send the file again.")
        storage.commit_received(tmp, key)
        committed = True
    except ClientDisconnect:
        return Response(status_code=400)
    except OSError as e:
        if e.errno in (errno.ENOSPC, errno.EDQUOT):
            raise AppError(507, ErrorCode.STORAGE_FULL, "Media storage is full. Nothing was kept; your draft "
                           "is unchanged.") from None
        raise AppError(503, ErrorCode.STORAGE_UNAVAILABLE, "Media storage is temporarily unavailable.") from None
    finally:
        if not committed:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
    return JSONResponse({"received_bytes": total})


@public_router.get("/delivery/{asset_id}", responses=err(403, 404, 416))
def delivery(asset_id: uuid.UUID, request: Request, exp: int | None = None, sig: str | None = None):
    """Time-limited read capability produced by the delivery contract (media/delivery.py)."""
    _local_only()
    with get_sessionmaker()() as db:
        a = db.execute(select(UploadAsset).where(UploadAsset.id == asset_id)).scalar_one_or_none()
    denied = AppError(403, ErrorCode.INVALID_SIGNATURE, "This media link is invalid or has expired.")
    if a is None or exp is None or not signing.verify(sig, "GET", a.id, a.storage_key, exp, a.content_type):
        raise denied
    if clock.now().timestamp() >= exp:
        raise AppError(403, ErrorCode.INVALID_SIGNATURE, "This media link has expired.",
                       headers={"X-Flipos-Reason": "expired"})
    if a.status != "READY":
        raise not_found("Asset")
    return _serve(a, request.headers.get("range"), "private, no-store")
