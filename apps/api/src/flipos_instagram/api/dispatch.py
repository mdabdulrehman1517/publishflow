"""Prompt 5: dispatch status and pause controls for ONE client (operator view).

Same conventions as every client route: membership resolved from the session (cross-client ids are 404),
permission checked before any lookup, mutations CSRF-protected (ClientMutationDep) and audited. A GLOBAL
pause is not reachable over HTTP; it is a privileged CLI command (``flipos dispatch-pause --global``).
Nothing here sends anything; these endpoints only read or write PostgreSQL.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy import select

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..dispatch import health, pause
from ..domain.permissions import role_allows
from ..errors import AppError, ErrorCode, FieldError, err, not_found
from ..models import InstagramConnection
from ..schemas import DispatchPauseIn, DispatchPauseOut
from ..services.drafts import audit

router = APIRouter(prefix="/clients/{client_id}", tags=["dispatch"])


def _target(db, ctx, body: DispatchPauseIn) -> tuple[str | None, str | None]:
    if body.scope == "client":
        if body.account_id is not None:
            raise AppError(422, ErrorCode.VALIDATION_FAILED, "account_id is only used with scope=account.",
                           fields=[FieldError(path="body.account_id", code="unexpected", message="Remove it.")])
        return None, None
    if not body.account_id:
        raise AppError(422, ErrorCode.VALIDATION_FAILED, "Choose the Instagram account to pause.",
                       fields=[FieldError(path="body.account_id", code="required", message="Required.")])
    conn = db.execute(select(InstagramConnection.environment).where(
        InstagramConnection.client_id == ctx.client.id,
        InstagramConnection.provider_account_id == body.account_id).limit(1)).first()
    if conn is None:
        raise not_found("Instagram account")  # another client's account looks exactly like a missing one
    return conn.environment, body.account_id


@router.get("/dispatch", responses=err(401, 403, 404))
def dispatch_status(ctx: ClientDep, db: DbDep):
    """Backlog, pauses and component health for this client. Counts only: no tokens, no payloads."""
    ctx.require("dispatch.read")
    out = health.summary(db, ctx.client.id)
    out["can_pause"] = role_allows(ctx.role, "dispatch.pause")
    return out


@router.post("/dispatch/pause", response_model=DispatchPauseOut, responses=err(401, 403, 404, 422, 429))
def dispatch_pause(body: DispatchPauseIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    """Stops new preparation and the due handoff for this client (or one account) until resumed. Work
    already handed off stays where it is; nothing is undone."""
    ctx.require("dispatch.pause")
    env, account = _target(db, ctx, body)
    row, created = pause.pause(db, scope=body.scope.upper(), client_id=ctx.client.id, environment=env,
                               account_id=account, reason=body.reason, actor_user_id=ctx.user.id, via="api")
    if created:
        audit(db, ctx, event_type="dispatch.paused", request_id=getattr(request.state, "request_id", None),
              details={"scope": row.scope, "account": account})
    db.commit()
    return DispatchPauseOut(scope=row.scope, account=row.target_account_id, since=row.created_at, changed=created)


@router.post("/dispatch/resume", response_model=DispatchPauseOut, responses=err(401, 403, 404, 422, 429))
def dispatch_resume(body: DispatchPauseIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    """Lifts the pause. Every held post is re-checked by the next sweep (late work becomes MISSED)."""
    ctx.require("dispatch.pause")
    env, account = _target(db, ctx, body)
    n = pause.resume(db, scope=body.scope.upper(), client_id=ctx.client.id, environment=env, account_id=account,
                     actor_user_id=ctx.user.id, via="api")
    if n:
        audit(db, ctx, event_type="dispatch.resumed", request_id=getattr(request.state, "request_id", None),
              details={"scope": body.scope.upper(), "account": account})
    db.commit()
    return DispatchPauseOut(scope=body.scope.upper(), account=account, since=None, changed=n > 0)
