from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..errors import err
from ..schemas import DraftCreate, DraftList, DraftOut, DraftUpdate, ReconcileIn, TransitionIn
from ..services import drafts as svc
from ..services.idempotency import Outcome, run_idempotent

router = APIRouter(prefix="/clients/{client_id}/drafts", tags=["drafts"])
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)]


def _rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _respond(response: Response, outcome: Outcome, replayed: bool, location: str | None = None):
    response.status_code = outcome.status_code
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    if location:
        response.headers["Location"] = location
    return outcome.body


@router.post("", response_model=DraftOut, status_code=201, responses=err(400, 401, 403, 404, 409, 422, 429))
def create(body: DraftCreate, ctx: ClientMutationDep, db: DbDep, request: Request, response: Response,
           idempotency_key: IdemKey = None):
    """Create a draft: caption, optional format and ordered VERIFIED asset IDs. ``Idempotency-Key`` is
    required; the key binds the canonical payload, including format and asset order."""
    ctx.require("post.create")

    def execute() -> Outcome:
        out = svc.create_draft(db, ctx, body.caption, _rid(request), body.format, body.media)
        return Outcome(201, out.model_dump(mode="json"), "scheduled_post", out.id)

    outcome, replayed = run_idempotent(
        db, client_id=ctx.client.id, target=f"client:{ctx.client.id}", operation="post.create",
        key=idempotency_key, payload=body.model_dump(mode="json"), execute=execute, required=True)
    loc = f"/api/clients/{ctx.client.id}/drafts/{outcome.resource_id}"
    return _respond(response, outcome, replayed, loc)


@router.get("", response_model=DraftList, responses=err(401, 403, 404, 422))
def list_(ctx: ClientDep, db: DbDep, status: str | None = Query(default=None, max_length=24),
          limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0)):
    items = svc.list_drafts(db, ctx, status=status, limit=limit, offset=offset)
    return DraftList(items=items, limit=limit, offset=offset)


@router.get("/{draft_id}", response_model=DraftOut, responses=err(401, 403, 404, 422))
def read(draft_id: uuid.UUID, ctx: ClientDep, db: DbDep):
    return svc.get_draft(db, ctx, draft_id)


@router.patch("/{draft_id}", response_model=DraftOut, responses=err(401, 403, 404, 409, 422, 429))
def update(draft_id: uuid.UUID, body: DraftUpdate, ctx: ClientMutationDep, db: DbDep, request: Request,
           response: Response, idempotency_key: IdemKey = None):
    """Edit caption, format and/or ordered media; every change is a new immutable revision. Fails with
    409 ``revision_conflict`` if ``expected_revision`` is stale. Omitted ``format``/``media`` are kept."""
    ctx.require("post.update")

    def execute() -> Outcome:
        out = svc.update_draft(db, ctx, draft_id, body.caption, body.expected_revision, _rid(request),
                               fmt=body.format, fmt_given="format" in body.model_fields_set, media=body.media,
                               audio=body.audio.stored() if body.audio else None,
                               audio_given="audio" in body.model_fields_set)
        return Outcome(200, out.model_dump(mode="json"), "scheduled_post", out.id)

    outcome, replayed = run_idempotent(
        db, client_id=ctx.client.id, target=f"post:{draft_id}", operation="post.update",
        # exclude_unset: "format omitted" (keep) and "format: null" (clear) must not hash alike
        key=idempotency_key, payload=body.model_dump(mode="json", exclude_unset=True), execute=execute)
    return _respond(response, outcome, replayed)


@router.post("/{draft_id}/reconcile", response_model=DraftOut, responses=err(401, 403, 404, 409, 422, 429))
def reconcile(draft_id: uuid.UUID, body: ReconcileIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    """Read-only reconciliation of a post held after a (simulated) publish attempt: schedules bounded
    provider READS and records a review note. It never publishes, re-sends or marks anything published."""
    return svc.reconcile(db, ctx, draft_id, expected_version=body.expected_version, note=body.note,
                         request_id=_rid(request))


@router.post("/{draft_id}/transitions", response_model=DraftOut,
             responses=err(401, 403, 404, 409, 422, 429))
def transition(draft_id: uuid.UUID, body: TransitionIn, ctx: ClientMutationDep, db: DbDep,
               request: Request, response: Response, idempotency_key: IdemKey = None):
    """Request a status change. Legality, role and schedulability are all enforced server-side."""
    svc.authorize_action(ctx, body.action)  # before any idempotent replay

    def execute() -> Outcome:
        out = svc.transition(db, ctx, draft_id, action=body.action, expected_version=body.expected_version,
                             revision_no=body.revision_no, request_id=_rid(request))
        return Outcome(200, out.model_dump(mode="json"), "scheduled_post", out.id)

    outcome, replayed = run_idempotent(
        db, client_id=ctx.client.id, target=f"post:{draft_id}", operation="post.transition",
        key=idempotency_key, payload=body.model_dump(mode="json"), execute=execute)
    return _respond(response, outcome, replayed)
