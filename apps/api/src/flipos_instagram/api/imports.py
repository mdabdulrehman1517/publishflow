"""Monthly import endpoints (Phase 4): template, preview (creates nothing), commit, receipts, results and
the error export. Nothing here publishes or contacts Instagram.

Permission is checked before any lookup or replay. Previews are visible only to the person who made
them; receipts and results to anyone with ``import.read`` in the same client; other clients see 404.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, Request, Response

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..errors import err
from ..scheduling import csvio
from ..scheduling import imports as svc
from ..schemas import ImportCommitIn, ImportPreviewIn

router = APIRouter(prefix="/clients/{client_id}/imports", tags=["imports"])
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)]
_CSV = "text/csv; charset=utf-8"


def _rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _csv(text: str, name: str) -> Response:
    return Response(content=text.encode("utf-8"), media_type=_CSV,
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "X-Content-Type-Options": "nosniff"})


@router.get("/template.csv", responses=err(401, 403, 404))
def template(ctx: ClientDep):
    ctx.require("import.read")
    return _csv(csvio.template(), "flipos-month-template.csv")


@router.post("/previews", status_code=201, responses=err(401, 403, 404, 409, 413, 422, 429))
def create_preview(body: ImportPreviewIn, ctx: ClientMutationDep, db: DbDep):
    """Check every row and store a review snapshot. Creates zero posts, whatever the file contains."""
    out = svc.preview(db, ctx, csv_text=body.csv_text, file_name=body.file_name, asset_ids=body.asset_ids,
                      disambiguation=body.disambiguation, external_ids=body.external_ids)
    db.commit()
    return out


@router.get("/previews/{preview_id}", responses=err(401, 403, 404, 422))
def read_preview(preview_id: uuid.UUID, ctx: ClientDep, db: DbDep,
                 only: Literal["problems", "errors"] | None = Query(default=None),
                 limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0)):
    return svc.get_preview(db, ctx, preview_id, limit=limit, offset=offset, only=only)


@router.get("/previews/{preview_id}/errors.csv", responses=err(401, 403, 404))
def preview_errors(preview_id: uuid.UUID, ctx: ClientDep, db: DbDep):
    return _csv(svc.errors_csv(db, ctx, preview_id), "flipos-import-problems.csv")


@router.post("/commits", responses=err(400, 401, 403, 404, 409, 422, 429))
def commit(body: ImportCommitIn, ctx: ClientMutationDep, db: DbDep, request: Request, response: Response,
           idempotency_key: IdemKey = None):
    """Schedule exactly the reviewed rows, or nothing. ``Idempotency-Key`` is required; repeating the same
    request returns the original receipt (``Idempotent-Replayed: true``), even after the preview expired."""
    out, replayed = svc.commit(db, ctx, preview_id=body.preview_id, content_hash=body.content_hash,
                               connection_id=body.destination.connection_id,
                               connection_generation=body.destination.connection_generation,
                               key=idempotency_key, request_id=_rid(request))
    if replayed:
        db.rollback()
        response.headers["Idempotent-Replayed"] = "true"
        response.status_code = 200
    else:
        db.commit()
        response.status_code = 201
        response.headers["Location"] = f"/api/clients/{ctx.client.id}/imports/batches/{out['id']}"
    return out


@router.get("/batches", responses=err(401, 403, 404, 422))
def find_batch(ctx: ClientDep, db: DbDep, idempotency_key: str = Query(min_length=1, max_length=128)):
    """Receipt recovery after a lost response: look the commit up by the key the browser kept."""
    return svc.get_batch(db, ctx, key=idempotency_key)


@router.get("/batches/{batch_id}", responses=err(401, 403, 404))
def read_batch(batch_id: uuid.UUID, ctx: ClientDep, db: DbDep):
    return svc.get_batch(db, ctx, batch_id=batch_id)


@router.get("/batches/{batch_id}/records", responses=err(401, 403, 404, 422))
def batch_records(batch_id: uuid.UUID, ctx: ClientDep, db: DbDep,
                  outcome: Literal["CREATED", "UNCHANGED", "KEPT_CANCELLED", "KEPT_EDITED"] | None = Query(default=None),
                  limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0)):
    return svc.list_records(db, ctx, batch_id, limit=limit, offset=offset, outcome=outcome)
