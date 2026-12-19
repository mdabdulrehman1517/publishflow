from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..domain.permissions import Role
from ..errors import AppError, ErrorCode, err, not_found
from ..models import Membership, PublishAuditLog, User
from ..schemas import AuditEventOut, MembershipOut, MembershipRoleIn
from ..services.drafts import audit

router = APIRouter(prefix="/clients/{client_id}", tags=["clients"])


def _member_out(m: Membership, u: User) -> MembershipOut:
    return MembershipOut(id=m.id, user_id=u.id, email=u.email, display_name=u.display_name, role=m.role)


@router.get("/memberships", response_model=list[MembershipOut], responses=err(401, 403, 404))
def list_memberships(ctx: ClientDep, db: DbDep):
    ctx.require("membership.read")
    rows = db.execute(
        select(Membership, User).join(User, User.id == Membership.user_id)
        .where(Membership.client_id == ctx.client.id).order_by(User.email)
    ).all()
    return [_member_out(m, u) for m, u in rows]


@router.patch("/memberships/{membership_id}", response_model=MembershipOut,
              responses=err(401, 403, 404, 409, 422, 429))
def change_role(membership_id: uuid.UUID, body: MembershipRoleIn, ctx: ClientMutationDep, db: DbDep,
                request: Request):
    """Role changes need ``membership.manage``. The caller's own role is never trusted from the body."""
    ctx.require("membership.manage")
    rows = db.execute(
        select(Membership).where(Membership.client_id == ctx.client.id).with_for_update()
    ).scalars().all()
    target = next((m for m in rows if m.id == membership_id), None)
    if target is None:
        raise not_found("Membership")
    demoting_admin = target.role == Role.ADMIN and body.role != Role.ADMIN
    if demoting_admin and sum(1 for m in rows if m.role == Role.ADMIN) <= 1:
        raise AppError(409, ErrorCode.LAST_ADMIN, "A client must keep at least one admin.")
    old = target.role
    target.role = body.role.value
    target.updated_at = func.now()
    audit(db, ctx, event_type="membership.role_changed", request_id=getattr(request.state, "request_id", None),
          details={"membership_id": str(target.id), "from": old, "to": target.role})
    user = db.get(User, target.user_id)
    db.commit()
    return _member_out(target, user)


@router.get("/audit-events", response_model=list[AuditEventOut], responses=err(401, 403, 404, 422))
def audit_events(ctx: ClientDep, db: DbDep, post_id: uuid.UUID | None = None,
                 limit: int = Query(default=50, ge=1, le=200)):
    ctx.require("audit.read")
    q = select(PublishAuditLog).where(PublishAuditLog.client_id == ctx.client.id)
    if post_id:
        q = q.where(PublishAuditLog.post_id == post_id)
    rows = db.execute(q.order_by(PublishAuditLog.id.desc()).limit(limit)).scalars().all()
    return [AuditEventOut.model_validate(r, from_attributes=True) for r in rows]


# Asset metadata and previews moved to api/media.py (Prompt 3); same path and same membership check.
