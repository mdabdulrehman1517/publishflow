from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select, update

from ..auth import AuthDep, DbDep, MutationAuthDep, check_origin
from ..errors import AppError, ErrorCode, err, not_found
from ..models import AuthSession, ClientAccount, Membership, User, WorkspaceInvite
from ..schemas import (
    AuthorizeOut,
    ClientOut,
    FacebookStartIn,
    InvitePreviewOut,
    InviteTokenIn,
    LoginIn,
    SelectClientIn,
    SessionOut,
    SignInOptionsOut,
    UserOut,
)
from ..security import (
    SESSION_COOKIE,
    csrf_token_for,
    hash_session_token,
    new_session_token,
    rate_limiter,
    verify_password,
)
from ..services import facebook_signin as fb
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
        facebook_available=fb.adapter() is not None,
        facebook_linked=auth_user.facebook_user_id is not None,
        facebook_only=auth_user.auth_issuer == "facebook",
    )


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _throttle(*keys: str) -> None:
    for key in keys:
        wait = rate_limiter.check(key, get_settings().login_rate_limit_per_minute)
        if wait is not None:
            raise AppError(429, ErrorCode.RATE_LIMITED, "Too many sign-in attempts. Try again shortly.",
                           headers={"Retry-After": str(wait)})


def _open_session(db, user: User) -> tuple[AuthSession, str]:
    token = new_session_token()
    first = db.execute(
        select(Membership.client_id).where(Membership.user_id == user.id).order_by(Membership.created_at)
    ).scalars().first()
    session = AuthSession(
        user_id=user.id,
        token_hash=hash_session_token(token),
        active_client_id=first,
        expires_at=datetime.now(UTC) + timedelta(hours=get_settings().session_ttl_hours),
    )
    db.add(session)
    db.flush()
    return session, token


def _set_session_cookie(response: Response, token: str) -> None:
    s = get_settings()
    response.set_cookie(
        SESSION_COOKIE, token, max_age=s.session_ttl_hours * 3600, httponly=True,
        secure=s.cookie_secure, samesite="lax", path="/",
    )


@router.post("/login", response_model=SessionOut, responses=err(401, 403, 422, 429))
def login(body: LoginIn, request: Request, response: Response, db: DbDep) -> SessionOut:
    check_origin(request)
    _throttle(f"login:ip:{_ip(request)}", f"login:email:{body.email.strip().lower()}")
    user = db.execute(select(User).where(User.email == body.email.strip().lower())).scalar_one_or_none()
    ok = verify_password(body.password, user.password_hash if user else None)
    if not ok or user is None or not user.is_active:
        raise AppError(401, ErrorCode.INVALID_CREDENTIALS, "Email or password is incorrect.")
    session, token = _open_session(db, user)
    out = _session_out(db, user, session)
    db.commit()
    _set_session_cookie(response, token)
    return out


@router.get("/options", response_model=SignInOptionsOut)
def sign_in_options() -> SignInOptionsOut:
    return SignInOptionsOut(facebook=fb.adapter() is not None)


def _go_to_facebook(response: Response, started: tuple[str, str]) -> AuthorizeOut:
    url, cookie = started
    response.set_cookie(fb.COOKIE, cookie, max_age=fb.TTL_SECONDS, httponly=True,
                        secure=get_settings().cookie_secure, samesite="lax", path="/api/")
    return AuthorizeOut(authorize_url=url)


def _invite_or_404(db, token: str) -> WorkspaceInvite:
    invite = fb.open_invite(db, token)
    if invite is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "This invite was already used, was cancelled or has expired. "
                                                 "Ask for a new one.")
    return invite


@router.post("/facebook/start", response_model=AuthorizeOut, responses=err(403, 404, 409, 422, 429))
def facebook_start(body: FacebookStartIn, request: Request, response: Response, db: DbDep) -> AuthorizeOut:
    """Sign in, or accept an invite, with Facebook. The browser navigates to ``authorize_url``."""
    check_origin(request)
    _throttle(f"facebook:ip:{_ip(request)}")
    return _go_to_facebook(response, fb.begin(invite=_invite_or_404(db, body.invite) if body.invite else None))


@router.post("/facebook/link", response_model=AuthorizeOut, responses=err(401, 403, 409, 429))
def facebook_link(auth: MutationAuthDep, response: Response) -> AuthorizeOut:
    """Let the person who is signed in use their Facebook account from now on."""
    return _go_to_facebook(response, fb.begin(session=auth.session))


@router.post("/facebook/unlink", response_model=SessionOut, responses=err(401, 403, 409, 429))
def facebook_unlink(auth: MutationAuthDep, db: DbDep) -> SessionOut:
    if auth.user.auth_issuer == "facebook":
        raise AppError(409, ErrorCode.ONLY_SIGN_IN, "Facebook is the only way to sign in to this account.")
    auth.user.facebook_user_id = None
    db.flush()
    out = _session_out(db, auth.user, auth.session)
    db.commit()
    return out


@router.post("/invite", response_model=InvitePreviewOut, responses=err(403, 404, 422, 429))
def invite_preview(body: InviteTokenIn, request: Request, db: DbDep) -> InvitePreviewOut:
    check_origin(request)
    _throttle(f"invite:ip:{_ip(request)}")
    invite = _invite_or_404(db, body.token)
    return InvitePreviewOut(client_name=db.get(ClientAccount, invite.client_id).name, role=invite.role)


def finish_facebook(db, request: Request, *, state: str, code: str | None, error: str | None) -> Response:
    """The return from Facebook, reached through the shared callback (api/instagram.py)."""
    done = fb.finish(db, request, state=state, code=code, error=error)
    resp = RedirectResponse(done.location, status_code=303)
    if done.user is not None:
        _, token = _open_session(db, done.user)
        db.commit()
        _set_session_cookie(resp, token)
    resp.delete_cookie(fb.COOKIE, path="/api/")
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    return resp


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
