"""LOCAL provider simulator for development and tests. NOT Meta, NOT a test double for production code.

Shaped like the provisional "Facebook Login with a linked Page" flow so the real callback, PKCE,
storage and authorization logic in ``flipos_instagram`` can be exercised end to end. Its URLs, scope
names and JSON fields are this simulator's own contract (docs/instagram/connections.md). Every person,
Page, account and token is synthetic and lives in process memory only.

It refuses to start when APP_ENV=production. It runs as the Compose service ``meta-sim`` under the
``sim`` profile, on its own browser-reachable origin, so the browser really leaves the web origin
and comes back through the registered callback.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

if os.environ.get("APP_ENV", "development") == "production":
    raise RuntimeError("meta_sim refuses to run with APP_ENV=production")

PAGE_SIZE = 2
CODE_TTL = 60
# Deliberately fake value used by tests to prove that provider error bodies never leak (T2-07).
LEAKY_FIXTURE_SECRET = "SIMSECRET-fixture-0f9e8d7c6b5a"


def _ig(acc_id: str, username: str, acc_type: str, story: bool = True) -> dict:
    return {"id": acc_id, "username": username, "account_type": acc_type,
            "capabilities": {"feed_image": acc_type in ("BUSINESS", "CREATOR"), "story": story}}


# Synthetic people. Keys are what the consent page offers.
PEOPLE: dict[str, dict] = {
    "avery": {
        "label": "Avery Agency: 6 Page results over 3 pages; the Roastery account is on page two",
        "expires_in": 5_184_000, "data_access_days": 90,
        "pages": [
            {"id": "pg-101", "name": "Acme Coffee - Old Page", "ig": None},
            {"id": "pg-102", "name": "Acme Coffee Events", "ig": _ig("1784100002001", "acme_events_sim", "BUSINESS")},
            {"id": "pg-103", "name": "Acme Coffee Roastery", "ig": _ig("1784100002002", "acme_roastery_sim", "BUSINESS")},
            {"id": "pg-104", "name": "Birch Creator Page", "ig": _ig("1784100002003", "birch_creator_sim", "CREATOR", story=False)},
            {"id": "pg-102", "name": "Acme Coffee Events", "ig": _ig("1784100002001", "acme_events_sim", "BUSINESS")},
            {"name": "Incomplete Page (no id)", "ig": {"username": "missing_id_sim"}},
        ],
    },
    "morgan": {
        "label": "Morgan Owner: one Page with a different Business account; token expiry not stated",
        "expires_in": None, "data_access_days": None,
        "pages": [{"id": "pg-301", "name": "Acme Coffee (new handle)", "ig": _ig("1784100003001", "acme_newhandle_sim", "BUSINESS")}],
    },
    "pat": {
        "label": "Pat Personal: a personal Instagram account and an unlinked Page",
        "expires_in": 5_184_000, "data_access_days": 90,
        "pages": [
            {"id": "pg-201", "name": "Pat's Bakery", "ig": _ig("1784100001001", "pat_personal_sim", "PERSONAL", story=False)},
            {"id": "pg-202", "name": "Pat Unlinked Page", "ig": None},
        ],
    },
    "empty": {"label": "Erin Empty: shares no Pages", "expires_in": None, "data_access_days": None, "pages": []},
    "loop": {"label": "Lou Loop: account list cursor repeats forever", "expires_in": None, "data_access_days": None,
             "pages": [], "behavior": "loop"},
    "malformed": {"label": "Mal Formed: account list response is malformed", "expires_in": None,
                  "data_access_days": None, "pages": [], "behavior": "malformed"},
    "slow": {"label": "Sid Slow: account list never answers in time", "expires_in": None, "data_access_days": None,
             "pages": [], "behavior": "slow"},
    "broken": {"label": "Bea Broken: token exchange fails with a 500 whose body contains a fake secret",
               "expires_in": None, "data_access_days": None, "pages": [], "behavior": "exchange_500"},
}


@dataclass
class Grant:
    person: str
    scopes: list[str]
    revoked: bool = False
    page_tokens: dict[str, str] = field(default_factory=dict)  # page_id -> token


class SimState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.codes: dict[str, dict] = {}
        self.tokens: dict[str, Grant] = {}       # user tokens
        self.page_tokens: dict[str, str] = {}    # page token -> user token
        self.outage = False
        self.slow_seconds = float(os.environ.get("SIM_SLOW_SECONDS", "5"))
        self.counters = {"codes_issued": 0, "codes_redeemed": 0, "tokens_revoked": 0}

    def grant_for(self, token: str) -> Grant | None:
        user_token = self.page_tokens.get(token, token)
        return self.tokens.get(user_token)


def _client_id() -> str:
    return os.environ.get("SIM_CLIENT_ID", "flipos-local-sim")


def _client_secret() -> str:
    return os.environ.get("SIM_CLIENT_SECRET", "")


def _redirect_uris() -> set[str]:
    raw = os.environ.get("SIM_REDIRECT_URIS", "http://localhost:3000/api/instagram/callback")
    return {u.strip() for u in raw.split(",") if u.strip()}


def _requested_scope_names(raw: str) -> list[str]:
    return [s for s in raw.split(",") if s][:20]


def _err(status: int, kind: str) -> JSONResponse:
    return JSONResponse({"error": {"type": kind}}, status_code=status)


def sign_event(secret: str, body: bytes, ts: int | None = None) -> str:
    ts = int(time.time()) if ts is None else ts
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def create_app(state: SimState | None = None) -> FastAPI:
    st = state or SimState()
    app = FastAPI(title="FlipOS LOCAL provider simulator (synthetic, not Meta)", docs_url=None, redoc_url=None)
    app.state.sim = st

    def _check_authorize_params(q: dict[str, str]) -> str | None:
        if q.get("client_id") != _client_id():
            return "unknown client_id"
        if q.get("redirect_uri") not in _redirect_uris():
            return "redirect_uri is not registered with the simulator"
        if q.get("response_type") != "code":
            return "response_type must be code"
        if q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
            return "PKCE S256 code_challenge is required"
        if not q.get("state"):
            return "state is required"
        return None

    def _bad(msg: str) -> HTMLResponse:
        return HTMLResponse(f"<h1>Simulator: request rejected</h1><p>{html.escape(msg)}</p>", status_code=400)

    @app.get("/dialog/oauth", response_class=HTMLResponse)
    def consent(request: Request):
        q = dict(request.query_params)
        problem = _check_authorize_params(q)
        if problem:
            return _bad(problem)  # never redirect to an unregistered URI
        scopes = _requested_scope_names(q.get("scope", ""))
        hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                         for k, v in q.items() if k in ("client_id", "redirect_uri", "state", "scope",
                                                        "code_challenge", "code_challenge_method"))
        people = "".join(
            f'<label class="row"><input type="radio" name="person" value="{k}"{" checked" if k == "avery" else ""}>'
            f' <b>{k}</b> <span>{html.escape(v["label"])}</span></label>' for k, v in PEOPLE.items())
        scope_boxes = "".join(
            f'<label class="row"><input type="checkbox" name="granted" value="{html.escape(s)}" checked> {html.escape(s)}</label>'
            for s in scopes)
        return f"""<!doctype html><html><head><meta charset="utf-8"><title>Simulated consent (not Meta)</title>
<style>body{{font-family:system-ui;max-width:720px;margin:2rem auto;padding:0 1rem}}
.banner{{background:#fef3c7;border:1px solid #f59e0b;padding:.75rem;border-radius:6px}}
.row{{display:block;margin:.35rem 0}} span{{color:#555}} button{{margin-right:.5rem;padding:.4rem .9rem}}</style></head>
<body><p class="banner" data-testid="sim-banner"><b>SIMULATED provider</b>: local synthetic consent screen. Not Meta,
no real account, nothing is published.</p>
<h1>Allow <code>{html.escape(q["client_id"])}</code> to access your synthetic Pages?</h1>
<form method="post" action="/dialog/oauth/decide">{hidden}
<fieldset><legend>Synthetic person</legend>{people}</fieldset>
<fieldset><legend>Permissions (untick to grant only some)</legend>{scope_boxes}</fieldset>
<p><button name="decision" value="allow" type="submit">Allow</button>
<button name="decision" value="cancel" type="submit">Cancel</button></p></form></body></html>"""

    @app.post("/dialog/oauth/decide")
    async def decide(request: Request):
        form = parse_qs((await request.body()).decode(), keep_blank_values=True)
        q = {k: v[0] for k, v in form.items() if k != "granted"}
        problem = _check_authorize_params({**q, "response_type": "code"})
        if problem:
            return _bad(problem)
        redirect_uri, state = q["redirect_uri"], q["state"]
        if q.get("decision") != "allow":
            return RedirectResponse(f"{redirect_uri}?{urlencode({'error': 'access_denied', 'error_reason': 'user_denied', 'state': state})}", 303)
        person = q.get("person", "")
        if person not in PEOPLE:
            return _bad("unknown synthetic person")
        requested = set(_requested_scope_names(q.get("scope", "")))
        granted = [s for s in form.get("granted", []) if s in requested]
        code = secrets.token_urlsafe(24)
        with st.lock:
            st.codes[code] = {"person": person, "scopes": granted, "redirect_uri": redirect_uri,
                              "challenge": q["code_challenge"], "expires": time.time() + CODE_TTL, "used": False}
            st.counters["codes_issued"] += 1
        return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", 303)

    def _bearer(request: Request) -> str | None:
        h = request.headers.get("authorization", "")
        return h[7:] if h.lower().startswith("bearer ") else None

    def _token_response(person: str, scopes: list[str]) -> dict:
        p = PEOPLE[person]
        token = "simtok_" + secrets.token_urlsafe(24)
        grant = Grant(person=person, scopes=scopes)
        for page in p["pages"]:
            if isinstance(page.get("id"), str):
                pt = "simpage_" + secrets.token_urlsafe(18)
                grant.page_tokens[page["id"]] = pt
                st.page_tokens[pt] = token
        st.tokens[token] = grant
        body = {"access_token": token, "token_type": "bearer", "token_class": "user",
                "user_id": f"fbu-{person}", "granted_scopes": scopes}
        if p["expires_in"]:
            body["expires_in"] = p["expires_in"]
        if p["data_access_days"]:
            body["data_access_expires_at"] = int(time.time()) + p["data_access_days"] * 86400
        return body

    @app.post("/oauth/token")
    async def token(request: Request):
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
        if form.get("client_id") != _client_id() or not hmac.compare_digest(form.get("client_secret", ""), _client_secret()):
            return _err(401, "invalid_client")
        with st.lock:
            if form.get("grant_type") == "sim_refresh":
                old = _bearer(request) or ""
                grant = st.grant_for(old)  # a user token or one of its Page tokens
                if grant is None or grant.revoked:
                    return _err(401, "token_revoked")
                grant.revoked = True  # rotation: the old token stops working
                return JSONResponse(_token_response(grant.person, grant.scopes))
            if form.get("grant_type") != "authorization_code":
                return _err(400, "unsupported_grant_type")
            c = st.codes.get(form.get("code", ""))
            if c is None or c["used"] or c["expires"] < time.time() or c["redirect_uri"] != form.get("redirect_uri"):
                return _err(400, "invalid_grant")
            c["used"] = True  # single use, even if the rest fails
            verifier = form.get("code_verifier", "")
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if not hmac.compare_digest(challenge, c["challenge"]):
                return _err(400, "invalid_grant")
            if PEOPLE[c["person"]].get("behavior") == "exchange_500":
                return JSONResponse({"error": {"message": f"internal failure while minting {LEAKY_FIXTURE_SECRET}",
                                               "access_token": LEAKY_FIXTURE_SECRET}}, status_code=500)
            st.counters["codes_redeemed"] += 1
            return JSONResponse(_token_response(c["person"], c["scopes"]))

    def _auth(request: Request) -> tuple[Grant | None, JSONResponse | None]:
        if st.outage:
            return None, _err(503, "temporarily_unavailable")
        tok = _bearer(request)
        grant = st.grant_for(tok) if tok else None
        if grant is None or grant.revoked:
            return None, _err(401, "token_revoked")
        return grant, None

    @app.get("/sim-graph/me/accounts")
    def accounts(request: Request, after: str | None = None):
        grant, bad = _auth(request)
        if bad:
            return bad
        p = PEOPLE[grant.person]
        behavior = p.get("behavior")
        if behavior == "loop":
            return {"data": [{"id": "pg-loop", "name": "Loop Page", "instagram_account": None}],
                    "paging": {"next_cursor": "c-loop"}}
        if behavior == "malformed":
            return Response("{\"data\": \"not-a-list\", ", media_type="application/json")
        if behavior == "slow":
            time.sleep(st.slow_seconds)
        start = int(after) if after and after.isdigit() else 0
        chunk = p["pages"][start:start + PAGE_SIZE]
        data = []
        for page in chunk:
            item = {k: v for k, v in page.items() if k != "ig"}
            if isinstance(page.get("id"), str):
                item["access_token"] = grant.page_tokens.get(page["id"])
            item["instagram_account"] = page.get("ig")
            data.append(item)
        nxt = str(start + PAGE_SIZE) if start + PAGE_SIZE < len(p["pages"]) else None
        return {"data": data, "paging": {"next_cursor": nxt}}

    @app.get("/sim-graph/accounts/{account_id}")
    def account(account_id: str, request: Request):
        grant, bad = _auth(request)
        if bad:
            return bad
        for page in PEOPLE[grant.person]["pages"]:
            ig = page.get("ig") or {}
            if ig.get("id") == account_id:
                return {"id": ig["id"], "username": ig.get("username"), "account_type": ig.get("account_type")}
        return _err(404, "not_found")

    @app.post("/oauth/revoke")
    def revoke(request: Request):
        tok = _bearer(request)
        with st.lock:
            grant = st.grant_for(tok) if tok else None
            if grant is not None and not grant.revoked:
                grant.revoked = True
                st.counters["tokens_revoked"] += 1
        return {"ok": True}

    # --- local admin controls (simulator only; for demos and tests) ---------------------------------
    @app.post("/sim/admin/outage")
    def outage(on: bool):
        st.outage = on
        return {"outage": st.outage}

    @app.post("/sim/admin/revoke-person")
    def revoke_person(person: str):
        n = 0
        with st.lock:
            for g in st.tokens.values():
                if g.person == person and not g.revoked:
                    g.revoked, n = True, n + 1
        return {"revoked": n}

    @app.get("/sim/admin/state")
    def admin_state():  # counts only: never tokens or codes
        return {"outage": st.outage, "people": list(PEOPLE), "counters": st.counters,
                "active_grants": sum(1 for g in st.tokens.values() if not g.revoked)}

    @app.post("/sim/admin/send-event")
    def send_event(person: str, event: str):
        """Builds and POSTs a signed synthetic deauthorize / data_deletion event to the API."""
        import httpx

        if event not in ("deauthorize", "data_deletion") or person not in PEOPLE:
            return _err(400, "bad_request")
        body = json.dumps({"event_id": str(uuid.uuid4()), "type": event, "user_id": f"fbu-{person}",
                           "issued_at": int(time.time())}).encode()
        target = os.environ.get("SIM_EVENT_TARGET", "http://api:8000/api/provider-events/simulated")
        r = httpx.post(target, content=body, timeout=5,
                       headers={"Content-Type": "application/json",
                                "X-Sim-Signature": sign_event(_client_secret(), body)})
        return {"delivered": r.status_code, "response": r.json() if r.headers.get("content-type", "").startswith("application/json") else None}

    from .publish import register as register_publish  # content-publishing endpoints + durable fault ledger

    register_publish(app, st, _auth, PEOPLE)
    return app


app = create_app()


def _install_log_redaction() -> None:
    try:
        from flipos_instagram.logredact import install
    except ImportError:  # pragma: no cover
        return
    install()


_install_log_redaction()
