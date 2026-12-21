from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import delete, func, select

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..domain.permissions import Role
from ..errors import AppError, ErrorCode, err, not_found
from ..models import Membership, PublishAuditLog, User, WorkspaceInvite
from ..schemas import AuditEventOut, InviteIn, InviteOut, MembershipOut, MembershipRoleIn
from ..services.drafts import audit
from ..services.facebook_signin import invite_hash
from ..settings import get_settings

router = APIRouter(prefix="/clients/{client_id}", tags=["clients"])
INVITE_DAYS = 7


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


@router.delete("/memberships/{membership_id}", status_code=204, responses=err(401, 403, 404, 409, 429))
def remove_member(membership_id: uuid.UUID, ctx: ClientMutationDep, db: DbDep, request: Request) -> Response:
    """End someone's access to this client. Their account and everything they made stay."""
    ctx.require("membership.manage")
    rows = db.execute(
        select(Membership).where(Membership.client_id == ctx.client.id).with_for_update()
    ).scalars().all()
    target = next((m for m in rows if m.id == membership_id), None)
    if target is None:
        raise not_found("Membership")
    if target.role == Role.ADMIN and sum(1 for m in rows if m.role == Role.ADMIN) <= 1:
        raise AppError(409, ErrorCode.LAST_ADMIN, "A client must keep at least one admin.")
    audit(db, ctx, event_type="membership.removed", request_id=getattr(request.state, "request_id", None),
          details={"user_id": str(target.user_id), "role": target.role})
    db.delete(target)
    db.commit()
    return Response(status_code=204)


@router.get("/invites", response_model=list[InviteOut], responses=err(401, 403, 404))
def list_invites(ctx: ClientDep, db: DbDep):
    ctx.require("membership.manage")
    rows = db.execute(select(WorkspaceInvite).where(
        WorkspaceInvite.client_id == ctx.client.id, WorkspaceInvite.accepted_at.is_(None),
        WorkspaceInvite.expires_at > func.now()).order_by(WorkspaceInvite.created_at)).scalars().all()
    return [InviteOut.model_validate(r, from_attributes=True) for r in rows]


@router.post("/invites", response_model=InviteOut, status_code=201, responses=err(401, 403, 404, 409, 422, 429))
def create_invite(body: InviteIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    """The link is in this answer only. It works once; a new invite for the same address replaces the old one."""
    ctx.require("membership.manage")
    email = body.email.strip().lower()
    if db.execute(select(Membership.id).join(User, User.id == Membership.user_id).where(
            Membership.client_id == ctx.client.id, User.email == email)).scalar_one_or_none():
        raise AppError(409, ErrorCode.ALREADY_MEMBER, "This person is already on the team.")
    db.execute(delete(WorkspaceInvite).where(
        WorkspaceInvite.client_id == ctx.client.id, WorkspaceInvite.email == email,
        WorkspaceInvite.accepted_at.is_(None)))
    token = secrets.token_urlsafe(32)
    invite = WorkspaceInvite(id=uuid.uuid4(), client_id=ctx.client.id, email=email, role=body.role.value,
                             token_hash=invite_hash(token), invited_by_user_id=ctx.user.id,
                             expires_at=datetime.now(UTC) + timedelta(days=INVITE_DAYS))
    db.add(invite)
    db.flush()
    audit(db, ctx, event_type="membership.invited", request_id=getattr(request.state, "request_id", None),
          details={"invite_id": str(invite.id), "role": invite.role})
    out = InviteOut.model_validate(invite, from_attributes=True)
    db.commit()
    # In the fragment, so the token never reaches a server log or a Referer header.
    out.url = f"{get_settings().public_web_origin.rstrip('/')}/invite#{token}"
    return out


@router.delete("/invites/{invite_id}", status_code=204, responses=err(401, 403, 404, 429))
def cancel_invite(invite_id: uuid.UUID, ctx: ClientMutationDep, db: DbDep) -> Response:
    ctx.require("membership.manage")
    done = db.execute(delete(WorkspaceInvite).where(
        WorkspaceInvite.id == invite_id, WorkspaceInvite.client_id == ctx.client.id,
        WorkspaceInvite.accepted_at.is_(None)).returning(WorkspaceInvite.id)).scalar_one_or_none()
    if done is None:
        raise not_found("Invite")
    db.commit()
    return Response(status_code=204)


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
