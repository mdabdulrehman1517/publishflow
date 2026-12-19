"""Authentication, CSRF, tenant membership and authorization dependencies.

Identity and tenant permissions come ONLY from the server-side session row and the memberships table;
nothing in a request body, header or path is trusted for who the caller is or what role they hold.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .domain.permissions import role_allows
from .errors import AppError, ErrorCode, forbidden, not_found, unauthenticated
from .models import AuthSession, ClientAccount, Membership, User
from .security import CSRF_HEADER, SESSION_COOKIE, csrf_matches, hash_session_token, rate_limiter
from .settings import get_settings

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@dataclass
class Auth:
    user: User
    session: AuthSession


@dataclass
class ClientContext:
    auth: Auth
    client: ClientAccount
    membership: Membership

    @property
    def user(self) -> User:
        return self.auth.user

    @property
    def role(self) -> str:
        return self.membership.role

    def require(self, action: str) -> None:
        if not role_allows(self.membership.role, action):
            raise forbidden()


def check_origin(request: Request) -> None:
    """Reject cross-origin unsafe requests. Origin is absent for same-origin non-browser clients."""
    origin = request.headers.get("origin")
    if origin is not None and origin.rstrip("/") not in get_settings().cors_origins:
        raise AppError(403, ErrorCode.ORIGIN_NOT_ALLOWED, "Request origin is not allowed.")


def get_auth(request: Request, db: Annotated[Session, Depends(get_db)]) -> Auth:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise unauthenticated()
    row = db.execute(
        select(AuthSession, User)
        .join(User, User.id == AuthSession.user_id)
        .where(AuthSession.token_hash == hash_session_token(token))
    ).first()
    if row is None:
        raise unauthenticated()
    session, user = row
    now = datetime.now(UTC)
    if session.revoked_at is not None or session.expires_at <= now or not user.is_active:
        raise unauthenticated()
    request.state.user_id = str(user.id)
    return Auth(user=user, session=session)


def get_mutation_auth(request: Request, auth: Annotated[Auth, Depends(get_auth)]) -> Auth:
    """Cookie-authenticated unsafe request: Origin check + CSRF token bound to the session + rate limit."""
    check_origin(request)
    if not csrf_matches(auth.session.id, request.headers.get(CSRF_HEADER)):
        raise AppError(403, ErrorCode.CSRF_FAILED, "Missing or invalid CSRF token.")
    wait = rate_limiter.check(
        f"mut:{auth.session.id}", get_settings().mutation_rate_limit_per_minute
    )
    if wait is not None:
        raise AppError(
            429, ErrorCode.RATE_LIMITED, "Too many requests.", headers={"Retry-After": str(wait)}
        )
    return auth


def _load_client_context(db: Session, auth: Auth, client_id: uuid.UUID) -> ClientContext:
    row = db.execute(
        select(ClientAccount, Membership)
        .join(Membership, Membership.client_id == ClientAccount.id)
        .where(
            ClientAccount.id == client_id,
            ClientAccount.is_active.is_(True),
            Membership.user_id == auth.user.id,
        )
    ).first()
    if row is None:
        raise not_found("Client")  # not a member == does not exist, as far as the caller can tell
    return ClientContext(auth=auth, client=row[0], membership=row[1])


def get_client_ctx(
    client_id: uuid.UUID,
    auth: Annotated[Auth, Depends(get_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> ClientContext:
    return _load_client_context(db, auth, client_id)


def get_client_mutation_ctx(
    client_id: uuid.UUID,
    auth: Annotated[Auth, Depends(get_mutation_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> ClientContext:
    return _load_client_context(db, auth, client_id)


AuthDep = Annotated[Auth, Depends(get_auth)]
MutationAuthDep = Annotated[Auth, Depends(get_mutation_auth)]
ClientDep = Annotated[ClientContext, Depends(get_client_ctx)]
ClientMutationDep = Annotated[ClientContext, Depends(get_client_mutation_ctx)]
DbDep = Annotated[Session, Depends(get_db)]
