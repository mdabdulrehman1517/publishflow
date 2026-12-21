"""Instagram account connection routes.

- Client-scoped routes reuse the membership dependency (another client's ID is 404) and the normal
  CSRF/Origin/rate-limit checks for every mutation.
- ``GET /api/instagram/callback`` is the single fixed redirect URI. It is reached through the web
  origin (Next.js proxies ``/api/*``), so the session cookie is first-party. It always answers with a
  303 to an allowlisted path carrying only a fixed result code: never the code, state or a token.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from ..auth import ClientDep, ClientMutationDep, DbDep
from ..errors import AppError, ErrorCode, err
from ..providers.simulated import ns
from ..schemas import ConnectionStatusOut, ConnectStartIn, ConnectStartOut, DisconnectIn, HealthOut, SelectIn
from ..services import connections as svc
from ..services import facebook_signin
from ..settings import get_settings
from .auth import finish_facebook

router = APIRouter(tags=["instagram"])
client_router = APIRouter(prefix="/clients/{client_id}/instagram", tags=["instagram"])


def _rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@client_router.get("", response_model=ConnectionStatusOut, responses=err(401, 403, 404))
def connection_status(ctx: ClientDep, db: DbDep):
    """Connection state for this client: mode, safe account fields, pending choice, permitted actions."""
    return svc.status(db, ctx)


@client_router.post("/connect", response_model=ConnectStartOut,
                    responses=err(401, 403, 404, 409, 422, 429, 503))
def connect(body: ConnectStartIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    """Start an authorization round trip. The browser navigates to ``authorize_url``."""
    return svc.start(db, ctx, body.return_path, _rid(request))


@client_router.post("/attempts/{attempt_id}/select", response_model=ConnectionStatusOut,
                    responses=err(401, 403, 404, 409, 422, 429, 502, 503))
def select(attempt_id: uuid.UUID, body: SelectIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    """Confirm one offered account by its opaque handle. Revalidated with the provider first."""
    return svc.select_account(db, ctx, attempt_id, body.handle, body.confirm_replace, _rid(request))


@client_router.post("/attempts/{attempt_id}/cancel", response_model=ConnectionStatusOut,
                    responses=err(401, 403, 404, 429))
def cancel(attempt_id: uuid.UUID, ctx: ClientMutationDep, db: DbDep):
    return svc.cancel_attempt(db, ctx, attempt_id)


@client_router.post("/check", response_model=HealthOut, responses=err(401, 403, 404, 409, 429, 503))
def check(ctx: ClientMutationDep, db: DbDep, request: Request):
    """On-demand health check. Temporary failures are retried and never block."""
    ctx.require("connection.check")
    return svc.health_out(svc.check_health(db, ctx.client.id, ctx.user.id, _rid(request)))


@client_router.post("/disconnect", response_model=ConnectionStatusOut, responses=err(401, 403, 404, 409, 422, 429))
def disconnect(body: DisconnectIn, ctx: ClientMutationDep, db: DbDep, request: Request):
    """Disconnect, delete stored credentials and stop every open attempt. Drafts are untouched."""
    return svc.disconnect(db, ctx, body.expected_generation, _rid(request))


@router.get("/instagram/callback", status_code=303, include_in_schema=True,
            responses={303: {"description": "Redirect to the allowlisted return path with a result code"}})
def oauth_callback(request: Request, db: DbDep, state: str | None = None, code: str | None = None,
                   error: str | None = None):
    if (state or "").startswith(facebook_signin.STATE_PREFIX):
        return finish_facebook(db, request, state=state, code=code, error=error)
    result = svc.handle_callback(db, request, state=state, code=code, error=error)
    resp = RedirectResponse(result.location(), status_code=303)
    resp.headers["Referrer-Policy"] = "no-referrer"  # the inbound URL carried code/state
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _verify_signature(secret: str, header: str | None, body: bytes, max_skew: int = 300) -> bool:
    if not header or not secret:
        return False
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        ts = int(parts.get("t", ""))
    except ValueError:
        return False
    if abs(time.time() - ts) > max_skew:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))


@router.post("/provider-events/simulated", responses=err(401, 404, 422))
async def simulated_provider_event(request: Request, db: DbDep):
    """Signed synthetic deauthorize / data-deletion events from the LOCAL simulator only. Not a Meta
    endpoint: the live product's event contract is unconfirmed, so no live route exists."""
    s = get_settings()
    if s.instagram_provider_mode != "simulated":
        raise AppError(404, ErrorCode.NOT_FOUND, "Not found.")
    body = await request.body()
    secret = s.sim_client_secret.get_secret_value() if s.sim_client_secret else ""
    if not _verify_signature(secret, request.headers.get("x-sim-signature"), body):
        raise AppError(401, ErrorCode.INVALID_SIGNATURE, "Event signature is missing, stale or invalid.")
    try:
        event = json.loads(body)
        etype, user = event["type"], event["user_id"]
        if etype not in ("deauthorize", "data_deletion") or not isinstance(user, str) or not user:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise AppError(422, ErrorCode.VALIDATION_FAILED, "Malformed event.") from None
    affected = svc.apply_provider_event(db, etype, ns(user))
    return JSONResponse({"ok": True, "type": etype, "connections_affected": affected})
