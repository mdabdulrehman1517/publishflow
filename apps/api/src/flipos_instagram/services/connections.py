"""Instagram account connection lifecycle: start, callback, selection, health, renewal, disconnect.

Rules (see docs/instagram/connections.md):
- Connecting a destination never grants FlipOS access: identity, tenant and role always come from the
  session and memberships. Nothing here changes the actor, active client, roles or any post.
- Every state change for one client's connection runs under ONE per-client advisory transaction lock
  (``_lock_client``). Writers re-read the attempt/connection under that lock and refuse if it moved,
  so a late callback, a paused confirmation or a stale renewal cannot restore access after a
  disconnect. Network calls never happen while the lock is held.
- ``generation`` guards connection writes; ``status='PENDING' -> 'EXCHANGING'`` is the single-use
  consumption of ``state``.
- Provider tokens and the PKCE verifier are stored encrypted (services/crypto.py) and only while needed.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Request
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from ..auth import ClientContext, _load_client_context, get_auth
from ..domain.permissions import role_allows
from ..errors import AppError, ErrorCode
from ..models import (
    ATTEMPT_OPEN_STATUSES,
    LIVE_CONNECTION_STATUSES,
    ConnectionCredential,
    InstagramConnection,
    OAuthAttempt,
    OAuthSelectionCandidate,
    PublishAuditLog,
)
from ..providers import registry
from ..providers.base import SAFE_MESSAGES, InstagramProviderAdapter, ProviderError, RawCandidate
from ..schemas import (
    AttemptSummaryOut,
    CandidateOut,
    CapabilityOut,
    ConnectionOut,
    ConnectionStatusOut,
    ConnectStartOut,
    HealthOut,
    SelectionOut,
)
from ..security import rate_limiter
from ..settings import get_settings
from .crypto import KeyRing, TokenDecryptError, TokenKeyUnavailable, aad_for, get_key_ring, key_id_of

log = logging.getLogger("flipos.connections")

LOCK_NAMESPACE = 727_002
CALLBACK_PATH = "/api/instagram/callback"
DEFAULT_RETURN = "/settings/instagram"
# PROFESSIONAL: the live API confirms a professional account without saying whether it is Business or Creator.
ELIGIBLE_TYPES = ("BUSINESS", "CREATOR", "PROFESSIONAL")
STATE_BY_STATUS = {"ACTIVE": "connected", "TEMP_UNAVAILABLE": "temporarily_unavailable",
                   "NEEDS_REAUTH": "reconnect_required"}

INELIGIBLE_MESSAGES = {
    "no_linked_instagram": "This Page has no linked Instagram professional account. Link one to the Page "
                           "in the provider's settings, then start again.",
    "personal_account": "This is a personal Instagram account. Switch it to a professional (Business or "
                        "Creator) account in Instagram, then start again.",
    "unsupported_account_type": "This Instagram account type is not supported on this connection path.",
}
CAPABILITY_REASONS = {
    "story": "Stories are not available for this account on this connection path. They need a Business account "
             "(on a live server, an operator confirms this with INSTAGRAM_STORIES_ENABLED).",
    "feed_image": "Feed image posts are not available for this account.",
}
FAILURE_MESSAGES = {
    **SAFE_MESSAGES,
    "cancelled": "You cancelled on the consent screen. Nothing was connected.",
    "provider_denied": "The provider did not authorize the request. Nothing was connected.",
    "missing_permissions": "Some required permissions were not granted, so nothing was connected. Start "
                           "again and allow every requested permission.",
    "missing_code": "The provider returned without an authorization code. Start again.",
    "no_pages": "No Pages were shared during consent. Start again and select the Page linked to the "
                "Instagram account.",
    "client_changed": "You switched clients during the connection. Start again from the client you want "
                      "to connect.",
    "expired": "The connection attempt expired. Start again.",
    "selection_expired": "The account choice expired. Start again.",
    "not_authorized": "Your role does not allow connecting accounts for this client.",
    "attempt_invalidated": "This attempt was stopped by a disconnect, sign-out or client switch. "
                           "Start again.",
    "ineligible_after_revalidation": "The provider no longer reports this account as eligible.",
    "replaced_by_new_attempt": "A newer connection attempt was started.",
    "token_key_unavailable": "Connection features are unavailable: the token encryption key is not "
                             "configured on this server.",
}


# --------------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(UTC)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _lock_client(db: Session, client_id: uuid.UUID) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:ns, hashtext(:cid))"),
               {"ns": LOCK_NAMESPACE, "cid": str(client_id)})


def _selection_handle(session_id: uuid.UUID, candidate_id: uuid.UUID) -> str:
    """Opaque handle bound to the session and candidate (and, via the candidate, to the attempt,
    actor and client). Recomputable for the same session only; the DB stores just its digest."""
    key = get_settings().session_secret.get_secret_value().encode()
    return hmac.new(key, f"selection-handle:{session_id}:{candidate_id}".encode(), hashlib.sha256).hexdigest()


def callback_uri() -> str:
    return get_settings().public_web_origin.rstrip("/") + CALLBACK_PATH


def _adapter() -> InstagramProviderAdapter:
    try:
        return registry.get_adapter()
    except registry.ProviderDisabled:
        raise AppError(409, ErrorCode.PROVIDER_DISABLED,
                       "Instagram connection is disabled on this server (INSTAGRAM_PROVIDER_MODE=disabled). "
                       "Sign-in and drafts still work.") from None
    except ProviderError:
        raise AppError(503, ErrorCode.PROVIDER_UNAVAILABLE, SAFE_MESSAGES["config"]) from None


def _ring() -> KeyRing:
    try:
        return get_key_ring()
    except TokenKeyUnavailable as exc:
        log.error("token key ring unavailable: %s", exc)  # message names the problem, never key material
        raise AppError(503, ErrorCode.TOKEN_KEY_UNAVAILABLE, FAILURE_MESSAGES["token_key_unavailable"]) from None


def _decrypt(ring: KeyRing, envelope: str, aad: str) -> str:
    try:
        return ring.decrypt(envelope, aad)
    except TokenKeyUnavailable as exc:
        log.error("stored secret needs an unconfigured key: %s", exc)
        raise AppError(503, ErrorCode.TOKEN_KEY_UNAVAILABLE, FAILURE_MESSAGES["token_key_unavailable"]) from None
    except TokenDecryptError:
        log.error("stored secret failed authentication (aad mismatch or tampering)")
        raise AppError(503, ErrorCode.TOKEN_KEY_UNAVAILABLE,
                       "A stored credential could not be read. Reconnect the account.") from None


def provider_app_error(e: ProviderError) -> AppError:
    if e.temporary:
        return AppError(503, ErrorCode.PROVIDER_UNAVAILABLE, e.safe_message, details={"category": e.category},
                        headers={"Retry-After": "30"})
    return AppError(502, ErrorCode.PROVIDER_REJECTED, e.safe_message, details={"category": e.category})


def _audit(db: Session, client_id: uuid.UUID, actor_user_id: uuid.UUID | None, event_type: str,
           details: dict, request_id: str | None = None) -> None:
    db.execute(PublishAuditLog.__table__.insert().values(
        client_id=client_id, post_id=None, actor_type="USER" if actor_user_id else "SYSTEM",
        actor_user_id=actor_user_id, event_type=event_type, request_id=request_id, details=details))


def classify(c: RawCandidate) -> tuple[bool, str | None]:
    if c.account_id is None:
        return False, "no_linked_instagram"
    if c.account_type == "PERSONAL":
        return False, "personal_account"
    if c.account_type not in ELIGIBLE_TYPES:
        return False, "unsupported_account_type"
    return True, None


def capabilities_out(caps: dict) -> dict[str, CapabilityOut]:
    return {k: CapabilityOut(allowed=bool(v),
                             reason=None if v else CAPABILITY_REASONS.get(k, "Not available for this account."))
            for k, v in sorted(caps.items())}


def require_capability(conn: InstagramConnection, capability: str) -> None:
    """Server-side gate for any future action that needs a capability (e.g. Stories)."""
    if not (conn.capabilities or {}).get(capability):
        raise AppError(422, ErrorCode.CAPABILITY_UNSUPPORTED,
                       CAPABILITY_REASONS.get(capability, "This account does not support that action."),
                       details={"capability": capability, "account_type": conn.account_type})


def live_connection(db: Session, client_id: uuid.UUID, *, for_update: bool = False) -> InstagramConnection | None:
    q = select(InstagramConnection).where(
        InstagramConnection.client_id == client_id,
        InstagramConnection.status.in_(LIVE_CONNECTION_STATUSES),
        InstagramConnection.environment != "local-seed",
    )
    if for_update:
        q = q.with_for_update().execution_options(populate_existing=True)
    return db.execute(q).scalar_one_or_none()


def connection_out(c: InstagramConnection) -> ConnectionOut:
    return ConnectionOut(
        id=c.id, simulated=c.environment == "simulated", environment=c.environment, provider=c.provider,
        status=c.status, username=c.display_username, account_type=c.account_type, page_name=c.page_name,
        granted_scopes=list(c.granted_scopes or []), capabilities=capabilities_out(c.capabilities or {}),
        token_class=c.token_class, token_expires_at=c.token_expires_at,
        token_expiry_known=c.token_expires_at is not None, data_access_expires_at=c.data_access_expires_at,
        generation=c.generation, connected_at=c.connected_at, last_health_at=c.last_health_at,
        last_health_status=c.last_health_status,
    )


def _wipe_attempt(db: Session, attempt_id: uuid.UUID) -> None:
    db.execute(delete(OAuthSelectionCandidate).where(OAuthSelectionCandidate.attempt_id == attempt_id))


def _close_attempt(db: Session, attempt: OAuthAttempt, status: str, failure_code: str | None,
                   **extra) -> bool:
    """Close an OPEN attempt and drop its secrets. Returns False if it was already closed."""
    row = db.execute(
        update(OAuthAttempt)
        .where(OAuthAttempt.id == attempt.id, OAuthAttempt.status.in_(ATTEMPT_OPEN_STATUSES))
        .values(status=status, failure_code=failure_code, pkce_verifier_ct=None, candidate_token_ct=None,
                finished_at=_now(), **extra)
        .returning(OAuthAttempt.id)
    ).scalar_one_or_none()
    _wipe_attempt(db, attempt.id)
    return row is not None


def invalidate_open_attempts(db: Session, *, client_id: uuid.UUID | None = None,
                             session_id: uuid.UUID | None = None, provider_user_id: str | None = None,
                             reason: str = "attempt_invalidated") -> int:
    q = update(OAuthAttempt).where(OAuthAttempt.status.in_(ATTEMPT_OPEN_STATUSES))
    if client_id is not None:
        q = q.where(OAuthAttempt.client_id == client_id)
    if session_id is not None:
        q = q.where(OAuthAttempt.session_id == session_id)
    if provider_user_id is not None:
        q = q.where(OAuthAttempt.provider_user_id == provider_user_id)
    ids = db.execute(q.values(status="INVALIDATED", failure_code=reason, pkce_verifier_ct=None,
                              candidate_token_ct=None, finished_at=_now())
                     .returning(OAuthAttempt.id)).scalars().all()
    if ids:
        db.execute(delete(OAuthSelectionCandidate).where(OAuthSelectionCandidate.attempt_id.in_(ids)))
    return len(ids)


def purge_expired_attempts(db: Session) -> int:
    """Expire open attempts past their deadline and delete their temporary secrets."""
    now = _now()
    ids = db.execute(
        update(OAuthAttempt)
        .where(
            ((OAuthAttempt.status.in_(("PENDING", "EXCHANGING"))) & (OAuthAttempt.expires_at <= now))
            | ((OAuthAttempt.status == "AWAITING_SELECTION") & (OAuthAttempt.selection_expires_at <= now))
        )
        .values(status="EXPIRED", failure_code="expired", pkce_verifier_ct=None, candidate_token_ct=None,
                finished_at=now)
        .returning(OAuthAttempt.id)
    ).scalars().all()
    if ids:
        db.execute(delete(OAuthSelectionCandidate).where(OAuthSelectionCandidate.attempt_id.in_(ids)))
    return len(ids)


def _retire(db: Session, conn: InstagramConnection, reason: str) -> None:
    db.execute(update(InstagramConnection).where(InstagramConnection.id == conn.id).values(
        status="DISCONNECTED", generation=InstagramConnection.generation + 1, disconnected_at=_now(),
        disconnect_reason=reason, updated_at=_now()))
    db.execute(delete(ConnectionCredential).where(ConnectionCredential.connection_id == conn.id))


def _store_credential(db: Session, ring: KeyRing, conn: InstagramConnection, token: str, kind: str,
                      *, user_token: str | None = None) -> None:
    """Replace the stored credential. ``user_token`` (live only) is kept beside a Page token because Instagram's
    audio library accepts nothing else; publishing always uses the Page token."""
    db.execute(delete(ConnectionCredential).where(ConnectionCredential.connection_id == conn.id))
    for k, value in ((kind, token), ("user", user_token if kind == "page" else None)):
        if not value:
            continue
        envelope = ring.encrypt(value, aad_for(f"credential:{k}", conn.client_id, conn.id))
        db.add(ConnectionCredential(id=uuid.uuid4(), client_id=conn.client_id, connection_id=conn.id,
                                    connection_generation=conn.generation, token_kind=k,
                                    key_id=key_id_of(envelope), ciphertext=envelope))


def _load_credential(db: Session, ring: KeyRing, conn: InstagramConnection, kind: str | None = None) -> str | None:
    q = select(ConnectionCredential).where(ConnectionCredential.connection_id == conn.id,
                                           ConnectionCredential.client_id == conn.client_id)
    if kind is not None:
        q = q.where(ConnectionCredential.token_kind == kind)
    cred = db.execute(q.order_by(ConnectionCredential.token_kind)).scalars().first()  # 'page' before 'user'
    if cred is None:
        return None
    return _decrypt(ring, cred.ciphertext, aad_for(f"credential:{cred.token_kind}", conn.client_id, conn.id))


# --------------------------------------------------------------------------------------------------
# status
# --------------------------------------------------------------------------------------------------
def _allowed_actions(ctx: ClientContext, enabled: bool, conn: InstagramConnection | None) -> list[str]:
    out: list[str] = []
    if not enabled:
        return out
    if role_allows(ctx.role, "connection.manage"):
        out += ["connect"] if conn is None else ["reconnect", "disconnect"]
    if conn is not None and conn.status != "NEEDS_REAUTH" and role_allows(ctx.role, "connection.check"):
        out.append("check")
    return out


def _selection_for(db: Session, ctx: ClientContext) -> SelectionOut | None:
    attempt = db.execute(
        select(OAuthAttempt).where(
            OAuthAttempt.client_id == ctx.client.id, OAuthAttempt.session_id == ctx.auth.session.id,
            OAuthAttempt.user_id == ctx.user.id, OAuthAttempt.status == "AWAITING_SELECTION",
            OAuthAttempt.selection_expires_at > _now())
        .order_by(OAuthAttempt.created_at.desc())
    ).scalars().first()
    if attempt is None:
        return None
    cands = db.execute(select(OAuthSelectionCandidate).where(
        OAuthSelectionCandidate.attempt_id == attempt.id, OAuthSelectionCandidate.client_id == ctx.client.id)
        .order_by(OAuthSelectionCandidate.position)).scalars().all()
    replaces = None
    if attempt.replaces_connection_id is not None:
        replaces = db.execute(select(InstagramConnection.display_username).where(
            InstagramConnection.id == attempt.replaces_connection_id,
            InstagramConnection.client_id == ctx.client.id)).scalar_one_or_none()
    return SelectionOut(
        attempt_id=attempt.id, expires_at=attempt.selection_expires_at,
        skipped_incomplete=attempt.skipped_incomplete, replaces_username=replaces,
        candidates=[CandidateOut(
            handle=_selection_handle(ctx.auth.session.id, c.id) if c.eligible else None,
            username=c.username, account_type=c.account_type, page_name=c.page_name, eligible=c.eligible,
            reason=c.ineligible_reason, reason_message=INELIGIBLE_MESSAGES.get(c.ineligible_reason or ""),
            capabilities=capabilities_out(c.capabilities or {})) for c in cands],
    )


def _last_attempt(db: Session, ctx: ClientContext) -> AttemptSummaryOut | None:
    a = db.execute(
        select(OAuthAttempt).where(OAuthAttempt.client_id == ctx.client.id,
                                   OAuthAttempt.session_id == ctx.auth.session.id)
        .order_by(OAuthAttempt.created_at.desc())
    ).scalars().first()
    if a is None or a.status not in ("FAILED", "CANCELLED", "EXPIRED", "INVALIDATED"):
        return None
    if a.finished_at and a.finished_at < _now() - timedelta(seconds=get_settings().oauth_attempt_ttl_seconds):
        return None
    return AttemptSummaryOut(attempt_id=a.id, status=a.status, failure_code=a.failure_code,
                             message=FAILURE_MESSAGES.get(a.failure_code or "", "The connection did not complete."),
                             missing_scopes=list(a.missing_scopes or []))


def status(db: Session, ctx: ClientContext) -> ConnectionStatusOut:
    ctx.require("connection.read")
    s = get_settings()
    enabled = s.provider_enabled
    purge_expired_attempts(db)
    db.commit()
    conn = live_connection(db, ctx.client.id)
    state = "disabled" if not enabled else (STATE_BY_STATUS[conn.status] if conn else "not_connected")
    label = {"disabled": "Disabled: no provider is configured",
             "simulated": "Simulated provider (local, synthetic; provisional Facebook Login flow)",
             "live": "Instagram through Meta Facebook Login"}[s.instagram_provider_mode]
    return ConnectionStatusOut(
        client_id=ctx.client.id, provider_mode=s.instagram_provider_mode, provider_label=label,
        live_publishing_enabled=s.live_publishing_enabled,
        state=state, connection=connection_out(conn) if conn else None,
        selection=_selection_for(db, ctx) if enabled else None,
        last_attempt=_last_attempt(db, ctx) if enabled else None,
        allowed_actions=_allowed_actions(ctx, enabled, conn),
    )


# --------------------------------------------------------------------------------------------------
# start
# --------------------------------------------------------------------------------------------------
def start(db: Session, ctx: ClientContext, return_path: str, request_id: str | None) -> ConnectStartOut:
    ctx.require("connection.manage")
    adapter = _adapter()
    ring = _ring()
    s = get_settings()
    purge_expired_attempts(db)
    # A new start supersedes this session's earlier open attempt for the same client (stale tabs).
    db.execute(update(OAuthAttempt).where(
        OAuthAttempt.client_id == ctx.client.id, OAuthAttempt.session_id == ctx.auth.session.id,
        OAuthAttempt.status.in_(ATTEMPT_OPEN_STATUSES)).values(
        status="INVALIDATED", failure_code="replaced_by_new_attempt", pkce_verifier_ct=None,
        candidate_token_ct=None, finished_at=_now()))
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    current = live_connection(db, ctx.client.id)
    attempt_id = uuid.uuid4()
    expires = _now() + timedelta(seconds=s.oauth_attempt_ttl_seconds)
    db.add(OAuthAttempt(
        id=attempt_id, client_id=ctx.client.id, user_id=ctx.user.id, session_id=ctx.auth.session.id,
        provider=adapter.name, environment=adapter.environment, state_digest=_sha256(state),
        pkce_verifier_ct=ring.encrypt(verifier, aad_for("pkce", ctx.client.id, attempt_id)),
        return_path=return_path, replaces_connection_id=current.id if current else None,
        status="PENDING", expires_at=expires))
    db.flush()
    _audit(db, ctx.client.id, ctx.user.id, "connection.connect_started",
           {"attempt_id": str(attempt_id), "environment": adapter.environment,
            "reconnect": current is not None}, request_id)
    db.commit()
    url = adapter.authorization_url(state=state, code_challenge=challenge, redirect_uri=callback_uri())
    return ConnectStartOut(attempt_id=attempt_id, authorize_url=url, expires_at=expires)


# --------------------------------------------------------------------------------------------------
# callback
# --------------------------------------------------------------------------------------------------
@dataclass
class CallbackResult:
    return_path: str
    result: str  # choose | cancelled | error
    reason: str | None = None

    def location(self) -> str:
        q = f"result={self.result}" + (f"&reason={self.reason}" if self.reason else "")
        return f"{self.return_path}?{q}"


def discover(adapter: InstagramProviderAdapter, user_token: str) -> tuple[list[RawCandidate], int]:
    """Read every candidate page, bounded by page count, an overall deadline and cursor-loop
    detection. Incomplete items are counted and hidden; duplicates (same account or Page) are dropped."""
    s = get_settings()
    deadline = time.monotonic() + s.discovery_deadline_seconds
    cursor: str | None = None
    seen_cursors: set[str] = set()
    seen: set[str] = set()
    out: list[RawCandidate] = []
    skipped = 0
    for _ in range(s.discovery_max_pages):
        if time.monotonic() > deadline:
            raise ProviderError("timeout")
        page = adapter.list_candidates(user_token=user_token, cursor=cursor)
        for item in page.items:
            if not item.complete:
                skipped += 1
                continue
            key = item.account_id or f"page:{item.page_id}"
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
        if page.next_cursor is None:
            return out, skipped
        if page.next_cursor in seen_cursors:
            raise ProviderError("pagination_loop")
        seen_cursors.add(page.next_cursor)
        cursor = page.next_cursor
    raise ProviderError("too_many_pages")


def _fail(db: Session, attempt: OAuthAttempt, code: str, *, status_: str = "FAILED", **extra) -> CallbackResult:
    _close_attempt(db, attempt, status_, code, **extra)
    _audit(db, attempt.client_id, attempt.user_id, "connection.attempt_failed",
           {"attempt_id": str(attempt.id), "reason": code})
    db.commit()
    return CallbackResult(attempt.return_path, "cancelled" if status_ == "CANCELLED" else "error", code)


def handle_callback(db: Session, request: Request, *, state: str | None, code: str | None,
                    error: str | None) -> CallbackResult:
    if not state or len(state) > 200:
        return CallbackResult(DEFAULT_RETURN, "error", "invalid_state")
    attempt = db.execute(select(OAuthAttempt).where(OAuthAttempt.state_digest == _sha256(state))).scalar_one_or_none()
    if attempt is None:
        return CallbackResult(DEFAULT_RETURN, "error", "invalid_state")

    # 1. Bind to the initiating session and actor. A different or missing session changes nothing.
    try:
        auth = get_auth(request, db)
    except AppError:
        return CallbackResult(attempt.return_path, "error", "session_expired")
    if auth.session.id != attempt.session_id or auth.user.id != attempt.user_id:
        return CallbackResult(attempt.return_path, "error", "session_mismatch")
    if rate_limiter.check(f"oauth-cb:{auth.session.id}", 20) is not None:
        return CallbackResult(attempt.return_path, "error", "rate_limited")
    if auth.session.active_client_id != attempt.client_id:
        return _fail(db, attempt, "client_changed", status_="INVALIDATED")

    # 2. Consume the state exactly once. Concurrent callbacks: only one UPDATE matches.
    consumed = db.execute(
        update(OAuthAttempt)
        .where(OAuthAttempt.id == attempt.id, OAuthAttempt.status == "PENDING", OAuthAttempt.expires_at > _now())
        .values(status="EXCHANGING", consumed_at=_now())
        .returning(OAuthAttempt.id)
    ).scalar_one_or_none()
    if consumed is None:
        db.rollback()
        db.refresh(attempt)
        if attempt.status == "PENDING":  # it exists but its deadline passed
            return _fail(db, attempt, "expired", status_="EXPIRED")
        return CallbackResult(attempt.return_path, "error", "replayed")
    db.commit()

    # 3. Re-check membership and role now: access may have changed since the start.
    try:
        ctx = _load_client_context(db, auth, attempt.client_id)
        ctx.require("connection.manage")
    except AppError:
        return _fail(db, attempt, "not_authorized")
    if error:
        if error == "access_denied":
            return _fail(db, attempt, "cancelled", status_="CANCELLED")
        return _fail(db, attempt, "provider_denied")
    if not code or len(code) > 2000:
        return _fail(db, attempt, "missing_code")

    try:
        adapter = registry.get_adapter()
        ring = get_key_ring()
        verifier = ring.decrypt(attempt.pkce_verifier_ct or "", aad_for("pkce", attempt.client_id, attempt.id))
    except (registry.ProviderDisabled, ProviderError, TokenKeyUnavailable, TokenDecryptError):
        return _fail(db, attempt, "token_key_unavailable" if get_settings().provider_enabled else "provider_denied")

    if adapter.environment != attempt.environment:   # the server was switched while the person was away
        return _fail(db, attempt, "provider_denied")

    # 4. Server-side exchange and discovery (no DB lock held during network calls).
    try:
        grant = adapter.exchange_code(code=code, code_verifier=verifier, redirect_uri=callback_uri())
    except ProviderError as e:
        log.warning("oauth exchange failed category=%s attempt=%s", e.category, attempt.id)
        return _fail(db, attempt, e.category)
    missing = sorted(adapter.required_scopes - grant.granted_scopes)
    if missing:
        return _fail(db, attempt, "missing_permissions", missing_scopes=missing,
                     granted_scopes=sorted(grant.granted_scopes))
    try:
        candidates, skipped = discover(adapter, grant.access_token)
    except ProviderError as e:
        log.warning("oauth discovery failed category=%s attempt=%s", e.category, attempt.id)
        return _fail(db, attempt, e.category)
    if not candidates:
        return _fail(db, attempt, "no_pages")

    # 5. Persist candidates only if the attempt is still ours (not invalidated meanwhile).
    _lock_client(db, attempt.client_id)
    current = db.execute(select(OAuthAttempt).where(OAuthAttempt.id == attempt.id).with_for_update()
                         .execution_options(populate_existing=True)).scalar_one()
    if current.status != "EXCHANGING":
        db.rollback()
        return CallbackResult(attempt.return_path, "error", "attempt_invalidated")
    try:
        ctx = _load_client_context(db, auth, attempt.client_id)
        ctx.require("connection.manage")
    except AppError:
        db.rollback()
        return _fail(db, current, "not_authorized")
    for pos, c in enumerate(candidates, start=1):
        eligible, reason = classify(c)
        cid = uuid.uuid4()
        db.add(OAuthSelectionCandidate(
            id=cid, client_id=attempt.client_id, attempt_id=attempt.id, position=pos,
            handle_digest=_sha256(_selection_handle(auth.session.id, cid)),
            provider_account_id=c.account_id, username=c.username,
            account_type=c.account_type, page_id=c.page_id, page_name=c.page_name, eligible=eligible,
            ineligible_reason=reason, capabilities=c.capabilities,
            page_token_ct=(ring.encrypt(c.page_token, aad_for("page_token", attempt.client_id, cid))
                           if eligible and c.page_token else None)))
    current.status = "AWAITING_SELECTION"
    current.pkce_verifier_ct = None
    current.candidate_token_ct = ring.encrypt(grant.access_token, aad_for("user_token", attempt.client_id, attempt.id))
    current.granted_scopes = sorted(grant.granted_scopes)
    current.provider_user_id = grant.provider_user_id
    current.token_class = grant.token_class
    current.token_expires_at = grant.expires_at
    current.data_access_expires_at = grant.data_access_expires_at
    current.skipped_incomplete = skipped
    current.selection_expires_at = _now() + timedelta(seconds=get_settings().selection_ttl_seconds)
    _audit(db, attempt.client_id, auth.user.id, "connection.candidates_found",
           {"attempt_id": str(attempt.id), "candidates": len(candidates),
            "eligible": sum(1 for c in candidates if classify(c)[0]), "skipped_incomplete": skipped})
    db.commit()
    return CallbackResult(attempt.return_path, "choose")


# --------------------------------------------------------------------------------------------------
# selection (confirm)
# --------------------------------------------------------------------------------------------------
def _own_attempt(db: Session, ctx: ClientContext, attempt_id: uuid.UUID, *, lock: bool = False) -> OAuthAttempt:
    q = select(OAuthAttempt).where(
        OAuthAttempt.id == attempt_id, OAuthAttempt.client_id == ctx.client.id,
        OAuthAttempt.session_id == ctx.auth.session.id, OAuthAttempt.user_id == ctx.user.id)
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    a = db.execute(q).scalar_one_or_none()
    if a is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "Connection attempt not found.")
    return a


def select_account(db: Session, ctx: ClientContext, attempt_id: uuid.UUID, handle: str, confirm_replace: bool,
                   request_id: str | None) -> ConnectionStatusOut:
    ctx.require("connection.manage")
    adapter = _adapter()
    ring = _ring()
    attempt = _own_attempt(db, ctx, attempt_id)
    if attempt.status != "AWAITING_SELECTION" or attempt.environment != adapter.environment:
        raise AppError(409, ErrorCode.ATTEMPT_NOT_OPEN, FAILURE_MESSAGES.get(attempt.failure_code or "",
                       "This connection attempt is no longer open. Start again."),
                       details={"status": attempt.status})
    if attempt.selection_expires_at is None or attempt.selection_expires_at <= _now():
        _close_attempt(db, attempt, "EXPIRED", "selection_expired")
        db.commit()
        raise AppError(409, ErrorCode.SELECTION_EXPIRED, FAILURE_MESSAGES["selection_expired"])
    cand = db.execute(select(OAuthSelectionCandidate).where(
        OAuthSelectionCandidate.attempt_id == attempt.id, OAuthSelectionCandidate.client_id == ctx.client.id,
        OAuthSelectionCandidate.handle_digest == _sha256(handle))).scalar_one_or_none()
    if cand is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "Selection not found.")
    if not cand.eligible:
        raise AppError(422, ErrorCode.ACCOUNT_INELIGIBLE, INELIGIBLE_MESSAGES.get(cand.ineligible_reason or "",
                       "This account cannot be connected."), details={"reason": cand.ineligible_reason})
    current = live_connection(db, ctx.client.id)
    if current is not None and current.provider_account_id != cand.provider_account_id and not confirm_replace:
        raise AppError(409, ErrorCode.REPLACEMENT_REQUIRES_CONFIRMATION,
                       f"This client is connected to @{current.display_username}. Confirm to replace it; "
                       "existing drafts keep their original account.",
                       details={"current_username": current.display_username})
    user_token = None
    if cand.page_token_ct:
        if adapter.environment == "live":
            user_token = _decrypt(ring, attempt.candidate_token_ct or "",
                                  aad_for("user_token", ctx.client.id, attempt.id))
        token, kind = _decrypt(ring, cand.page_token_ct, aad_for("page_token", ctx.client.id, cand.id)), "page"
    else:
        token, kind = _decrypt(ring, attempt.candidate_token_ct or "",
                               aad_for("user_token", ctx.client.id, attempt.id)), "user"
    account_id, cand_id = cand.provider_account_id or "", cand.id
    db.rollback()  # end the read transaction before the network call (expires loaded objects)

    # Revalidate identity and eligibility with the provider immediately before committing.
    try:
        info = adapter.get_account(token=token, account_id=account_id)
    except ProviderError as e:
        if not e.temporary:
            a = _own_attempt(db, ctx, attempt_id)
            _close_attempt(db, a, "FAILED", e.category)
            db.commit()
        raise provider_app_error(e) from None
    if info.account_type not in ELIGIBLE_TYPES:
        a = _own_attempt(db, ctx, attempt_id)
        _close_attempt(db, a, "FAILED", "ineligible_after_revalidation")
        db.commit()
        raise AppError(422, ErrorCode.ACCOUNT_INELIGIBLE, FAILURE_MESSAGES["ineligible_after_revalidation"])

    # Final write: serialized per client, re-checking everything that may have changed.
    _lock_client(db, ctx.client.id)
    attempt = _own_attempt(db, ctx, attempt_id, lock=True)
    if attempt.status != "AWAITING_SELECTION":
        db.rollback()
        raise AppError(409, ErrorCode.ATTEMPT_NOT_OPEN, FAILURE_MESSAGES.get(attempt.failure_code or "",
                       "This connection attempt is no longer open. Start again."),
                       details={"status": attempt.status})
    ctx = _load_client_context(db, ctx.auth, ctx.client.id)  # membership re-read inside the transaction
    ctx.require("connection.manage")
    cand = db.get(OAuthSelectionCandidate, cand_id, populate_existing=True)
    if cand is None:
        db.rollback()
        raise AppError(409, ErrorCode.ATTEMPT_NOT_OPEN, "This connection attempt is no longer open. Start again.")
    current = live_connection(db, ctx.client.id, for_update=True)
    if current is not None and current.provider_account_id != cand.provider_account_id:
        if not confirm_replace:
            db.rollback()
            raise AppError(409, ErrorCode.REPLACEMENT_REQUIRES_CONFIRMATION,
                           f"This client is connected to @{current.display_username}. Confirm to replace it.",
                           details={"current_username": current.display_username})
        _retire(db, current, "replaced")
        _audit(db, ctx.client.id, ctx.user.id, "connection.replaced",
               {"connection_id": str(current.id), "username": current.display_username,
                "generation": current.generation + 1}, request_id)
    conn = db.execute(select(InstagramConnection).where(
        InstagramConnection.client_id == ctx.client.id,
        InstagramConnection.provider_account_id == cand.provider_account_id)
        .with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
    values = dict(
        status="ACTIVE", provider_user_id=attempt.provider_user_id, page_id=cand.page_id, page_name=cand.page_name,
        display_username=info.username or cand.username, account_type=info.account_type,
        granted_scopes=list(attempt.granted_scopes or []), capabilities=dict(cand.capabilities or {}),
        token_class=kind if kind == "page" else attempt.token_class, token_expires_at=attempt.token_expires_at,
        data_access_expires_at=attempt.data_access_expires_at, connected_at=_now(),
        connected_by_user_id=ctx.user.id, disconnected_at=None, disconnect_reason=None, last_health_at=_now(),
        last_health_status="ok", health_failures=0, updated_at=_now())
    if conn is None:
        conn = InstagramConnection(id=uuid.uuid4(), client_id=ctx.client.id, provider=attempt.provider,
                                   environment=attempt.environment, provider_account_id=cand.provider_account_id,
                                   generation=1, **values)
        db.add(conn)
        event = "connection.connected"
    else:
        for k, v in values.items():
            setattr(conn, k, v)
        conn.generation = conn.generation + 1
        event = "connection.reconnected"
    db.flush()
    _store_credential(db, ring, conn, token, kind, user_token=user_token)
    _close_attempt(db, attempt, "COMPLETED", None)
    _audit(db, ctx.client.id, ctx.user.id, event,
           {"connection_id": str(conn.id), "username": conn.display_username, "account_type": conn.account_type,
            "environment": conn.environment, "generation": conn.generation}, request_id)
    db.commit()
    return status(db, ctx)


def cancel_attempt(db: Session, ctx: ClientContext, attempt_id: uuid.UUID) -> ConnectionStatusOut:
    ctx.require("connection.manage")
    attempt = _own_attempt(db, ctx, attempt_id)
    _close_attempt(db, attempt, "CANCELLED", "cancelled")
    db.commit()
    return status(db, ctx)


# --------------------------------------------------------------------------------------------------
# disconnect
# --------------------------------------------------------------------------------------------------
def disconnect(db: Session, ctx: ClientContext, expected_generation: int, request_id: str | None,
               *, reason: str = "disconnected_by_operator") -> ConnectionStatusOut:
    ctx.require("connection.manage")
    _lock_client(db, ctx.client.id)
    conn = live_connection(db, ctx.client.id, for_update=True)
    if conn is None:
        db.rollback()
        raise AppError(409, ErrorCode.NOT_CONNECTED, "This client has no connected Instagram account.")
    if conn.generation != expected_generation:
        db.rollback()
        raise AppError(409, ErrorCode.CONNECTION_CHANGED,
                       "The connection changed since you loaded it. Reload and try again.",
                       details={"current_generation": conn.generation})
    token = None
    try:  # best-effort provider revoke after commit; disconnect itself never depends on the key
        token = _load_credential(db, get_key_ring(), conn)
    except (TokenKeyUnavailable, AppError):
        log.warning("disconnect: stored credential unreadable; provider revoke skipped")
    invalidate_open_attempts(db, client_id=ctx.client.id)
    _retire(db, conn, reason)
    _audit(db, ctx.client.id, ctx.user.id, "connection.disconnected",
           {"connection_id": str(conn.id), "username": conn.display_username, "generation": conn.generation + 1},
           request_id)
    db.commit()
    if token:
        try:
            registry.get_adapter().revoke(token=token)
        except (registry.ProviderDisabled, ProviderError) as e:
            log.warning("disconnect: provider revoke not confirmed (%s)", getattr(e, "category", "disabled"))
    return status(db, ctx)


# --------------------------------------------------------------------------------------------------
# health and renewal
# --------------------------------------------------------------------------------------------------
@dataclass
class HealthResult:
    status: str  # ok | temporarily_unavailable | reconnect_required
    attempts: int
    message: str
    connection: InstagramConnection


def check_health(db: Session, client_id: uuid.UUID, actor_user_id: uuid.UUID | None,
                 request_id: str | None = None, *, sleep=time.sleep) -> HealthResult:
    """Temporary failures are retried (bounded) and never block; only a CONFIRMED authorization
    failure moves the connection to NEEDS_REAUTH. The write is generation-guarded."""
    s = get_settings()
    adapter = _adapter()
    ring = _ring()
    conn = live_connection(db, client_id)
    if conn is None:
        raise AppError(409, ErrorCode.NOT_CONNECTED, "This client has no connected Instagram account.")
    gen, before, conn_id, account_id = conn.generation, conn.status, conn.id, conn.provider_account_id
    token = _load_credential(db, ring, conn)
    db.rollback()
    outcome, attempts = "ok", 0
    if token is None:
        outcome = "reconnect_required"
    else:
        for i in range(s.health_check_attempts):
            attempts += 1
            try:
                adapter.get_account(token=token, account_id=account_id)
                outcome = "ok"
                break
            except ProviderError as e:
                if e.category == "auth_revoked":
                    outcome = "reconnect_required"
                    break
                outcome = "temporarily_unavailable"  # outage, timeout, malformed: not proof of revocation
                if i + 1 < s.health_check_attempts:
                    sleep(s.health_retry_backoff_seconds * (i + 1))
    _lock_client(db, client_id)
    q = update(InstagramConnection).where(
        InstagramConnection.id == conn_id, InstagramConnection.generation == gen,
        InstagramConnection.status.in_(LIVE_CONNECTION_STATUSES))
    if outcome == "ok":
        q = q.values(status="ACTIVE", last_health_at=_now(), last_health_status="ok", health_failures=0,
                     updated_at=_now())
    elif outcome == "temporarily_unavailable":
        q = q.values(status="TEMP_UNAVAILABLE", last_health_at=_now(), last_health_status="temporarily_unavailable",
                     health_failures=InstagramConnection.health_failures + 1, updated_at=_now())
    else:
        q = q.values(status="NEEDS_REAUTH", last_health_at=_now(), last_health_status="auth_revoked",
                     generation=InstagramConnection.generation + 1, updated_at=_now())
    updated = db.execute(q.returning(InstagramConnection)).scalar_one_or_none()
    if updated is None:
        db.rollback()
        raise AppError(409, ErrorCode.CONNECTION_CHANGED,
                       "The connection changed while it was being checked. Reload and try again.")
    if outcome == "reconnect_required":
        db.execute(delete(ConnectionCredential).where(ConnectionCredential.connection_id == conn_id))
    if updated.status != before:
        _audit(db, client_id, actor_user_id, "connection.health_changed",
               {"connection_id": str(conn_id), "from": before, "to": updated.status, "attempts": attempts}, request_id)
    db.commit()
    message = {"ok": "The provider confirmed the connection.",
               "temporarily_unavailable": "The provider could not be reached. The connection is kept and will be "
                                          "checked again; nothing is blocked.",
               "reconnect_required": "The provider confirmed this authorization is no longer valid. Reconnect "
                                     "the account."}[outcome]
    return HealthResult(outcome, attempts, message, updated)


def health_out(r: HealthResult) -> HealthOut:
    return HealthOut(status=r.status, attempts=r.attempts, message=r.message, connection=connection_out(r.connection))


def renew(db: Session, client_id: uuid.UUID, *, before_write=None) -> bool:
    """Refresh the stored credential when the adapter supports it. Returns False (and stores nothing)
    if the connection changed meanwhile: a renewal can never resurrect a disconnected connection."""
    adapter = _adapter()
    if not adapter.supports_refresh:
        return False
    ring = _ring()
    conn = live_connection(db, client_id)
    if conn is None or conn.status == "NEEDS_REAUTH":
        return False
    gen, conn_id = conn.generation, conn.id
    token = _load_credential(db, ring, conn)
    db.rollback()
    if token is None:
        return False
    try:
        grant = adapter.refresh(token=token)
    except ProviderError as e:
        log.warning("renewal failed category=%s", e.category)
        return False
    if before_write is not None:  # test seam used only by race tests
        before_write()
    _lock_client(db, client_id)
    updated = db.execute(
        update(InstagramConnection)
        .where(InstagramConnection.id == conn_id, InstagramConnection.generation == gen,
               InstagramConnection.status.in_(LIVE_CONNECTION_STATUSES))
        .values(generation=gen + 1, token_class=grant.token_class, token_expires_at=grant.expires_at,
                data_access_expires_at=grant.data_access_expires_at, updated_at=_now())
        .returning(InstagramConnection)
    ).scalar_one_or_none()
    if updated is None:
        db.rollback()
        log.info("stale renewal discarded connection=%s", conn_id)
        with contextlib.suppress(ProviderError):  # best effort: drop the token we will not store
            adapter.revoke(token=grant.access_token)
        return False
    _store_credential(db, ring, updated, grant.access_token, "user")
    _audit(db, client_id, None, "connection.renewed", {"connection_id": str(conn_id), "generation": gen + 1})
    db.commit()
    return True


# --------------------------------------------------------------------------------------------------
# provider events (simulated product contract only) and key rotation
# --------------------------------------------------------------------------------------------------
def apply_provider_event(db: Session, event_type: str, provider_user_id: str) -> int:
    """deauthorize: retire live connections authorized by that provider user and drop credentials.
    data_deletion: the same, plus scrub stored provider profile fields on every row for that user.
    Opaque account IDs stay so existing posts keep pointing at the account they were written for."""
    conns = db.execute(select(InstagramConnection).where(
        InstagramConnection.provider_user_id == provider_user_id)).scalars().all()
    affected = 0
    for client_id in sorted({c.client_id for c in conns}, key=str):
        _lock_client(db, client_id)
    invalidate_open_attempts(db, provider_user_id=provider_user_id, reason="attempt_invalidated")
    for c in conns:
        db.refresh(c)
        if c.status in LIVE_CONNECTION_STATUSES:
            _retire(db, c, "provider_deauthorized" if event_type == "deauthorize" else "data_deletion_request")
            affected += 1
        db.execute(delete(ConnectionCredential).where(ConnectionCredential.connection_id == c.id))
        if event_type == "data_deletion":
            db.execute(update(InstagramConnection).where(InstagramConnection.id == c.id).values(
                display_username=None, page_name=None, page_id=None, granted_scopes=[], capabilities={},
                provider_user_id=None, updated_at=_now()))
        _audit(db, c.client_id, None, f"connection.provider_{event_type}", {"connection_id": str(c.id)})
    db.commit()
    return affected


def rotate_token_keys(db: Session) -> dict[str, int]:
    """Re-encrypt every stored secret under the active key. All-or-nothing: if any value needs a key
    that is not configured, nothing is written."""
    ring = get_key_ring()
    counts = {"credentials": 0, "attempt_secrets": 0, "candidate_tokens": 0}
    for cred in db.execute(select(ConnectionCredential).with_for_update()).scalars():
        if cred.key_id != ring.active:
            aad = aad_for(f"credential:{cred.token_kind}", cred.client_id, cred.connection_id)
            cred.ciphertext = ring.encrypt(ring.decrypt(cred.ciphertext, aad), aad)
            cred.key_id = ring.active
            counts["credentials"] += 1
    for a in db.execute(select(OAuthAttempt).where(OAuthAttempt.status.in_(ATTEMPT_OPEN_STATUSES))
                        .with_for_update()).scalars():
        for col, purpose in (("pkce_verifier_ct", "pkce"), ("candidate_token_ct", "user_token")):
            v = getattr(a, col)
            if v and key_id_of(v) != ring.active:
                aad = aad_for(purpose, a.client_id, a.id)
                setattr(a, col, ring.encrypt(ring.decrypt(v, aad), aad))
                counts["attempt_secrets"] += 1
    for c in db.execute(select(OAuthSelectionCandidate).where(OAuthSelectionCandidate.page_token_ct.is_not(None))
                        .with_for_update()).scalars():
        if key_id_of(c.page_token_ct) != ring.active:
            aad = aad_for("page_token", c.client_id, c.id)
            c.page_token_ct = ring.encrypt(ring.decrypt(c.page_token_ct, aad), aad)
            counts["candidate_tokens"] += 1
    db.commit()
    return counts
