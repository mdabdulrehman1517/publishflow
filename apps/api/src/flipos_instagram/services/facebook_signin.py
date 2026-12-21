"""Sign in to PublishFlow with Facebook.

- A Facebook account opens PublishFlow only if it is already linked to a user or arrives with an unused invite. Nobody
  is matched by e-mail address or name, and an unknown Facebook account is refused.
- It shares the Meta app and the one registered redirect address with the Instagram connection. ``STATE_PREFIX`` tells
  the two apart; the Instagram flow looks its own state up in the database, so neither can be used for the other.
- The round trip is bound to the browser by a short-lived signed HttpOnly cookie. Only ``public_profile`` is asked for
  and no Facebook token is stored: signing in never connects an Instagram account.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import get_auth
from ..errors import AppError, ErrorCode
from ..models import AuthSession, ClientAccount, Membership, PublishAuditLog, User, WorkspaceInvite
from ..providers import registry
from ..providers.base import ProviderError
from ..providers.facebook import FacebookLoginAdapter
from ..security import hash_password
from ..settings import get_settings
from .connections import callback_uri

log = logging.getLogger("flipos.signin")

STATE_PREFIX = "signin."
COOKIE = "flipos_signin"
TTL_SECONDS = 600


@dataclass
class Outcome:
    location: str                 # fixed paths and codes only
    user: User | None = None      # set = open a session for this user


class _Refused(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


def adapter() -> FacebookLoginAdapter | None:
    """None when this server has no real Meta app: the button is then not offered."""
    if get_settings().instagram_provider_mode != "live":
        return None
    try:
        a = registry.get_adapter()
    except (registry.ProviderDisabled, ProviderError):
        return None
    return a if isinstance(a, FacebookLoginAdapter) else None


def _mac(kind: str, value: str) -> str:
    key = get_settings().session_secret.get_secret_value().encode()
    return hmac.new(key, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def invite_hash(token: str) -> str:
    return _mac("invite", token)


def _invite(db: Session, cond, *, for_update: bool = False) -> WorkspaceInvite | None:
    q = (select(WorkspaceInvite).join(ClientAccount, ClientAccount.id == WorkspaceInvite.client_id)
         .where(cond, WorkspaceInvite.accepted_at.is_(None), WorkspaceInvite.expires_at > datetime.now(UTC),
                ClientAccount.is_active.is_(True)))
    return db.execute(q.with_for_update(of=WorkspaceInvite) if for_update else q).scalar_one_or_none()


def open_invite(db: Session, token: str) -> WorkspaceInvite | None:
    return _invite(db, WorkspaceInvite.token_hash == invite_hash(token))


def begin(*, session: AuthSession | None = None, invite: WorkspaceInvite | None = None) -> tuple[str, str]:
    """(authorize_url, cookie value). ``session``: link Facebook to the user who is signed in."""
    a = adapter()
    if a is None:
        raise AppError(409, ErrorCode.PROVIDER_DISABLED, "Facebook sign-in is not set up on this server.")
    state = STATE_PREFIX + secrets.token_urlsafe(32)
    payload = base64.urlsafe_b64encode(json.dumps({
        "state": state, "exp": int(time.time()) + TTL_SECONDS, "session": str(session.id) if session else None,
        "invite": str(invite.id) if invite else None}).encode()).decode()
    return a.sign_in_url(state=state, redirect_uri=callback_uri()), f"{payload}.{_mac('signin-cookie', payload)}"


def _read_cookie(value: str | None, state: str) -> dict:
    payload, _, mac = (value or "").rpartition(".")
    if not payload or not hmac.compare_digest(_mac("signin-cookie", payload).encode(), mac.encode()):
        raise _Refused("expired")
    data = json.loads(base64.urlsafe_b64decode(payload))
    if data["exp"] < time.time() or not hmac.compare_digest(data["state"].encode(), state.encode()):
        raise _Refused("expired")
    return data


def finish(db: Session, request: Request, *, state: str, code: str | None, error: str | None) -> Outcome:
    linking = False
    try:
        data = _read_cookie(request.cookies.get(COOKIE), state)
        linking = data["session"] is not None
        if error or not code:
            raise _Refused("cancelled")
        a = adapter()
        if a is None:
            raise _Refused("unavailable")
        try:
            facebook_id, name = a.sign_in_identity(code=code, redirect_uri=callback_uri())
        except ProviderError as e:
            log.warning("facebook sign-in failed: %s", e.category)
            raise _Refused("unavailable" if e.temporary or e.category == "config" else "failed") from None
        if linking:
            return _link(db, request, data["session"], facebook_id)
        user = db.execute(select(User).where(User.facebook_user_id == facebook_id)).scalar_one_or_none()
        if user is not None and not user.is_active:
            raise _Refused("no_access")
        if data["invite"]:
            user = _accept(db, uuid.UUID(data["invite"]), user, facebook_id, name)
        elif user is None:
            raise _Refused("no_access")
        return Outcome("/dashboard", user)
    except IntegrityError:      # the same Facebook account or e-mail was taken by a request at the same moment
        db.rollback()
        reason = "in_use"
    except _Refused as r:
        db.rollback()
        reason = r.code
    return Outcome(f"/settings/team?facebook={reason}" if linking else f"/login?facebook={reason}")


def _link(db: Session, request: Request, session_id: str, facebook_id: str) -> Outcome:
    try:
        auth = get_auth(request, db)
    except AppError:
        raise _Refused("expired") from None
    if str(auth.session.id) != session_id:      # signed out or changed user in between
        raise _Refused("expired")
    owner = db.execute(select(User.id).where(User.facebook_user_id == facebook_id)).scalar_one_or_none()
    if owner not in (None, auth.user.id):
        raise _Refused("in_use")
    auth.user.facebook_user_id = facebook_id
    db.commit()
    return Outcome("/settings/team?facebook=linked")


def _accept(db: Session, invite_id: uuid.UUID, user: User | None, facebook_id: str, name: str) -> User:
    invite = _invite(db, WorkspaceInvite.id == invite_id, for_update=True)
    if invite is None:
        raise _Refused("invite_invalid")
    if user is None:
        # An invite must not become a way into an existing account that happens to use the same address.
        if db.execute(select(User.id).where(User.email == invite.email)).scalar_one_or_none():
            raise _Refused("email_exists")
        user = User(id=uuid.uuid4(), email=invite.email, display_name=name[:200] or invite.email,
                    password_hash=hash_password(secrets.token_urlsafe(32)), auth_issuer="facebook",
                    facebook_user_id=facebook_id)
        db.add(user)
        db.flush()
    member = db.execute(select(Membership.id).where(
        Membership.user_id == user.id, Membership.client_id == invite.client_id)).scalar_one_or_none()
    if member is None:          # an existing member keeps the role they have
        db.add(Membership(user_id=user.id, client_id=invite.client_id, role=invite.role))
    invite.accepted_at = datetime.now(UTC)
    db.execute(PublishAuditLog.__table__.insert().values(
        client_id=invite.client_id, post_id=None, actor_type="USER", actor_user_id=user.id,
        event_type="membership.invite_accepted", details={"invite_id": str(invite.id), "role": invite.role}))
    db.flush()
    return user
