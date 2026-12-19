"""Single-post scheduling endpoints (Phase 4). Nothing here dispatches: PENDING is a saved schedule only.

Permission is checked before any lookup or idempotent replay, so a caller without the right learns
nothing about the post. Every mutation is CSRF-protected (ClientMutationDep) and version-checked.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..errors import err
from ..scheduling import service as sched
from ..schemas import ApproveIn, DraftOut, ScheduleIn, ScheduleListOut, VersionIn
from ..services import drafts as drafts_svc
from ..services.idempotency import Outcome, run_idempotent

router = APIRouter(prefix="/clients/{client_id}", tags=["scheduling"])
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)]


def _rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _run(db, ctx, response: Response, draft_id: uuid.UUID, operation: str, key: str | None, payload: dict, fn):
    def execute() -> Outcome:
        out = fn()
        return Outcome(200, out.model_dump(mode="json"), "scheduled_post", out.id)

    outcome, replayed = run_idempotent(db, client_id=ctx.client.id, target=f"post:{draft_id}", operation=operation,
                                       key=key, payload=payload, execute=execute)
    response.status_code = outcome.status_code
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return outcome.body


@router.post("/drafts/{draft_id}/schedule", response_model=DraftOut, responses=err(401, 403, 404, 409, 422, 429))
def schedule(draft_id: uuid.UUID, body: ScheduleIn, ctx: ClientMutationDep, db: DbDep, request: Request,
             response: Response, idempotency_key: IdemKey = None):
    """DRAFT -> PENDING for a client without review. ``destination`` must be the simulated account the
    operator confirmed (id + generation); a different or changed one is refused with 409, never swapped."""
    ctx.require("post.schedule")
    return _run(db, ctx, response, draft_id, "post.schedule", idempotency_key, body.model_dump(mode="json"),
                lambda: sched.schedule(db, ctx, draft_id, body, submit=False, request_id=_rid(request)))


@router.post("/drafts/{draft_id}/submit", response_model=DraftOut, responses=err(401, 403, 404, 409, 422, 429))
def submit(draft_id: uuid.UUID, body: ScheduleIn, ctx: ClientMutationDep, db: DbDep, request: Request,
           response: Response, idempotency_key: IdemKey = None):
    """DRAFT -> AWAITING_APPROVAL with the same validation as schedule."""
    ctx.require("post.submit")
    return _run(db, ctx, response, draft_id, "post.submit", idempotency_key, body.model_dump(mode="json"),
                lambda: sched.schedule(db, ctx, draft_id, body, submit=True, request_id=_rid(request)))


@router.post("/drafts/{draft_id}/approve", response_model=DraftOut, responses=err(401, 403, 404, 409, 422, 429))
def approve(draft_id: uuid.UUID, body: ApproveIn, ctx: ClientMutationDep, db: DbDep, request: Request,
            response: Response, idempotency_key: IdemKey = None):
    """AWAITING_APPROVAL -> PENDING for exactly ``revision_no``; everything is rechecked at DB time."""
    ctx.require("post.approve")
    return _run(db, ctx, response, draft_id, "post.approve", idempotency_key, body.model_dump(mode="json"),
                lambda: sched.approve(db, ctx, draft_id, expected_version=body.expected_version,
                                      revision_no=body.revision_no, request_id=_rid(request)))


@router.post("/drafts/{draft_id}/reschedule", response_model=DraftOut,
             responses=err(401, 403, 404, 409, 422, 429))
def reschedule(draft_id: uuid.UUID, body: ScheduleIn, ctx: ClientMutationDep, db: DbDep, request: Request,
               response: Response, idempotency_key: IdemKey = None):
    """New time for a saved schedule. New revision and generation; any approval is reset."""
    ctx.require("post.schedule")
    return _run(db, ctx, response, draft_id, "post.reschedule", idempotency_key, body.model_dump(mode="json"),
                lambda: sched.reschedule(db, ctx, draft_id, body, request_id=_rid(request)))


@router.post("/drafts/{draft_id}/cancel", response_model=DraftOut, responses=err(401, 403, 404, 409, 422, 429))
def cancel(draft_id: uuid.UUID, body: VersionIn, ctx: ClientMutationDep, db: DbDep, request: Request,
           response: Response, idempotency_key: IdemKey = None):
    """Cancel keeps every revision, the audit trail and any external_id (so an import cannot recreate it)."""
    ctx.require("post.cancel")
    return _run(db, ctx, response, draft_id, "post.cancel", idempotency_key, body.model_dump(mode="json"),
                lambda: drafts_svc.transition(db, ctx, draft_id, action="cancel",
                                              expected_version=body.expected_version, revision_no=None,
                                              request_id=_rid(request)))


@router.get("/schedule", response_model=ScheduleListOut, responses=err(401, 403, 404, 422))
def schedule_range(ctx: ClientDep, db: DbDep,
                   month: str | None = Query(default=None, max_length=7, description="YYYY-MM in the display zone"),
                   from_: Annotated[datetime | None, Query(alias="from")] = None,
                   to: Annotated[datetime | None, Query()] = None,
                   tz: str | None = Query(default=None, max_length=64, description="IANA display zone"),
                   status: str | None = Query(default=None, max_length=24),
                   limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0)):
    """Posts whose UTC instant falls in [start, end). A month is the half-open interval between local
    month starts in the display zone; the display zone never moves an instant."""
    if (from_ and from_.tzinfo is None) or (to and to.tzinfo is None):
        from ..errors import AppError, ErrorCode
        raise AppError(422, ErrorCode.VALIDATION_FAILED, "from/to need an explicit offset or Z.")
    return sched.list_range(db, ctx, month=month, start=from_, end=to, display_tz=tz, status=status,
                            limit=limit, offset=offset)
