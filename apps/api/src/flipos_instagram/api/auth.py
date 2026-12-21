from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from sqlalchemy import select, update

from ..auth import AuthDep, DbDep, MutationAuthDep, check_origin
from ..errors import AppError, ErrorCode, err, not_found
from ..models import AuthSession, ClientAccount, Membership, User
from ..schemas import ClientOut, LoginIn, SelectClientIn, SessionOut, UserOut
from ..security import (
    SESSION_COOKIE,
    csrf_token_for,
    hash_session_token,
    new_session_token,
    rate_limiter,
    verify_password,
)
from ..services.connections import invalidate_open_attempts
from ..settings import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])


def _session_out(db, auth_user: User, session: AuthSession) -> SessionOut:
    rows = db.execute(
        select(ClientAccount, Membership)
        .join(Membership, Membership.client_id == ClientAccount.id)
        .where(Membership.user_id == auth_user.id, ClientAccount.is_active.is_(True))
        .order_by(ClientAccount.name)
    ).all()
    return SessionOut(
        user=UserOut(id=auth_user.id, email=auth_user.email, display_name=auth_user.display_name),
        memberships=[
            ClientOut(client_id=c.id, name=c.name, slug=c.slug, timezone=c.timezone,
                      requires_approval=c.requires_approval, role=m.role)
            for c, m in rows
        ],
        active_client_id=session.active_client_id,
        csrf_token=csrf_token_for(session.id),
        instagram_provider_mode=get_settings().instagram_provider_mode,
        live_publishing_enabled=get_settings().live_publishing_enabled,
    )


@router.post("/login", response_model=SessionOut, responses=err(401, 403, 422, 429))
def login(body: LoginIn, request: Request, response: Response, db: DbDep) -> SessionOut:
    check_origin(request)
    s = get_settings()
    ip = request.client.host if request.client else "unknown"
    for key in (f"login:ip:{ip}", f"login:email:{body.email.strip().lower()}"):
        wait = rate_limiter.check(key, s.login_rate_limit_per_minute)
        if wait is not None:
            raise AppError(429, ErrorCode.RATE_LIMITED, "Too many sign-in attempts. Try again shortly.",
                           headers={"Retry-After": str(wait)})
    user = db.execute(select(User).where(User.email == body.email.strip().lower())).scalar_one_or_none()
    ok = verify_password(body.password, user.password_hash if user else None)
    if not ok or user is None or not user.is_active:
        raise AppError(401, ErrorCode.INVALID_CREDENTIALS, "Email or password is incorrect.")
    token = new_session_token()
    first = db.execute(
        select(Membership.client_id).where(Membership.user_id == user.id).order_by(Membership.created_at)
    ).scalars().first()
    session = AuthSession(
        user_id=user.id,
        token_hash=hash_session_token(token),
        active_client_id=first,
        expires_at=datetime.now(UTC) + timedelta(hours=s.session_ttl_hours),
    )
    db.add(session)
    db.flush()
    out = _session_out(db, user, session)
    db.commit()
    response.set_cookie(
        SESSION_COOKIE, token, max_age=s.session_ttl_hours * 3600, httponly=True,
        secure=s.cookie_secure, samesite="lax", path="/",
    )
    return out


@router.get("/session", response_model=SessionOut, responses=err(401))
def session_lookup(auth: AuthDep, db: DbDep) -> SessionOut:
    return _session_out(db, auth.user, auth.session)


@router.post("/logout", status_code=204, responses=err(401, 403, 429))
def logout(auth: MutationAuthDep, db: DbDep, response: Response) -> Response:
    db.execute(update(AuthSession).where(AuthSession.id == auth.session.id).values(revoked_at=datetime.now(UTC)))
    # A late provider callback for this session must not complete after sign-out.
    invalidate_open_attempts(db, session_id=auth.session.id)
    db.commit()
    resp = Response(status_code=204)
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@router.post("/select-client", response_model=SessionOut, responses=err(401, 403, 404, 422, 429))
def select_client(body: SelectClientIn, auth: MutationAuthDep, db: DbDep) -> SessionOut:
    member = db.execute(
        select(Membership.id)
        .join(ClientAccount, ClientAccount.id == Membership.client_id)
        .where(Membership.user_id == auth.user.id, Membership.client_id == body.client_id,
               ClientAccount.is_active.is_(True))
    ).scalar_one_or_none()
    if member is None:
        raise not_found("Client")
    if auth.session.active_client_id != body.client_id:
        # Pending connection state belongs to the client it was started for; switching drops it.
        invalidate_open_attempts(db, session_id=auth.session.id, reason="client_changed")
    auth.session.active_client_id = body.client_id
    db.flush()
    out = _session_out(db, auth.user, auth.session)
    db.commit()
    return out
