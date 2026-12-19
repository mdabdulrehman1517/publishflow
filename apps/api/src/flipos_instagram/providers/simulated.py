"""Adapter for the LOCAL simulator (``devtools/meta_sim``), shaped like the provisional
Facebook-Login-with-linked-Page flow. It is not Meta: paths, scope names and fields are the
simulator's own documented contract (docs/instagram/connections.md), so nothing here asserts a Meta
Graph version, permission list, or token lifetime.

Safety:
- Identity namespace: every provider ID is stored as ``sim:<id>``; live IDs can never collide or be
  promoted (a DB CHECK enforces the prefix per environment).
- Egress: the HTTP client may only reach the configured simulator host. Any other host raises
  before a socket is opened.
- Tokens go in the Authorization header or a POST body, never a URL query.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit

import httpx

from .base import AccountInfo, CandidatePage, ProviderError, RawCandidate, TokenGrant

PREFIX = "sim:"
REQUESTED_SCOPES = ("sim_pages_show_list", "sim_instagram_basic", "sim_instagram_content_publish")


class EgressBlocked(RuntimeError):
    pass


class AllowlistTransport(httpx.BaseTransport):
    """Refuses any request whose scheme/host/port is not the simulator's."""

    def __init__(self, inner: httpx.BaseTransport, allowed_base: str) -> None:
        u = urlsplit(allowed_base)
        self._allowed = (u.scheme, u.hostname, u.port)
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        target = (request.url.scheme, request.url.host, request.url.port)
        if target != self._allowed:
            raise EgressBlocked(f"egress to {request.url.scheme}://{request.url.host} is not allowed")
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


def ns(raw_id: object) -> str:
    return PREFIX + str(raw_id)


def un_ns(account_id: str) -> str:
    if not account_id.startswith(PREFIX):
        raise ProviderError("config")  # a live/foreign ID must never reach the simulator
    return account_id[len(PREFIX):]


def _epoch(v: object) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise ProviderError("malformed")
    return datetime.fromtimestamp(v, UTC)


class SimulatedFacebookLoginAdapter:
    name = "meta-facebook-login"
    environment = "simulated"
    login_product = "facebook-login (provisional, simulated)"
    requested_scopes = REQUESTED_SCOPES
    required_scopes = frozenset(REQUESTED_SCOPES)
    supports_pkce = True
    supports_refresh = True  # the simulator's own contract; NOT assumed for the live product

    def __init__(self, *, http: httpx.Client, public_url: str, client_id: str, client_secret: str) -> None:
        self._http = http
        self._public = public_url.rstrip("/")
        self._client_id = client_id
        self._client_secret = client_secret

    # --- helpers -------------------------------------------------------------------------------
    def _call(self, method: str, path: str, *, token: str | None = None, data: dict | None = None,
              params: dict | None = None) -> dict:
        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        try:
            r = self._http.request(method, path, headers=headers, data=data, params=params)
        except EgressBlocked:
            raise ProviderError("config") from None
        except httpx.TimeoutException:
            raise ProviderError("timeout") from None
        except httpx.TransportError:
            raise ProviderError("upstream_unavailable") from None
        if r.status_code >= 500:
            raise ProviderError("upstream_unavailable", r.status_code)
        try:
            body = r.json()
        except ValueError:
            raise ProviderError("malformed", r.status_code) from None
        if not isinstance(body, dict):
            raise ProviderError("malformed", r.status_code)
        if r.status_code in (401, 403):
            kind = (body.get("error") or {}).get("type") if isinstance(body.get("error"), dict) else None
            raise ProviderError("invalid_grant" if kind == "invalid_grant" else "auth_revoked", r.status_code)
        if r.status_code == 400:
            raise ProviderError("invalid_grant", r.status_code)
        if r.status_code != 200:
            raise ProviderError("malformed", r.status_code)
        return body

    def _grant(self, body: dict) -> TokenGrant:
        token, user, scopes = body.get("access_token"), body.get("user_id"), body.get("granted_scopes")
        if not isinstance(token, str) or not token or not isinstance(user, str) or not user:
            raise ProviderError("malformed")
        if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
            raise ProviderError("malformed")
        expires_in = body.get("expires_in")
        if expires_in is not None and (isinstance(expires_in, bool) or not isinstance(expires_in, int)
                                       or expires_in <= 0):
            raise ProviderError("malformed")
        return TokenGrant(
            access_token=token,
            token_class=str(body.get("token_class") or "user"),
            provider_user_id=ns(user),
            granted_scopes=frozenset(scopes),
            # Only what the provider states. Absent == unknown; nothing is invented.
            expires_at=datetime.now(UTC) + timedelta(seconds=expires_in) if expires_in else None,
            data_access_expires_at=_epoch(body.get("data_access_expires_at")),
        )

    # --- contract ------------------------------------------------------------------------------
    def authorization_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        q = urlencode({
            "client_id": self._client_id, "redirect_uri": redirect_uri, "state": state,
            "response_type": "code", "scope": ",".join(self.requested_scopes),
            "code_challenge": code_challenge, "code_challenge_method": "S256",
        })
        return f"{self._public}/dialog/oauth?{q}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenGrant:
        body = self._call("POST", "/oauth/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": self._client_id, "client_secret": self._client_secret,
            "code_verifier": code_verifier,
        })
        return self._grant(body)

    def list_candidates(self, *, user_token: str, cursor: str | None) -> CandidatePage:
        body = self._call("GET", "/sim-graph/me/accounts", token=user_token,
                          params={"after": cursor} if cursor else None)
        data, paging = body.get("data"), body.get("paging", {})
        if not isinstance(data, list) or not isinstance(paging, dict):
            raise ProviderError("malformed")
        nxt = paging.get("next_cursor")
        if nxt is not None and (not isinstance(nxt, str) or not nxt):
            raise ProviderError("malformed")
        return CandidatePage(items=[self._candidate(it) for it in data], next_cursor=nxt)

    @staticmethod
    def _candidate(item: object) -> RawCandidate:
        if not isinstance(item, dict):
            return RawCandidate(None, None, None, None, None, {}, complete=False)
        page_id, page_name = item.get("id"), item.get("name")
        ig = item.get("instagram_account")
        page_ok = isinstance(page_id, str) and page_id and isinstance(page_name, str)
        if ig is None:
            return RawCandidate(page_id if page_ok else None, page_name if page_ok else None, None, None,
                                None, {}, complete=bool(page_ok))
        if not isinstance(ig, dict):
            return RawCandidate(None, None, None, None, None, {}, complete=False)
        acc_id, username, acc_type = ig.get("id"), ig.get("username"), ig.get("account_type")
        caps = ig.get("capabilities") if isinstance(ig.get("capabilities"), dict) else {}
        token = item.get("access_token") if isinstance(item.get("access_token"), str) else None
        complete = bool(page_ok and isinstance(acc_id, str) and acc_id and isinstance(username, str)
                        and username and isinstance(acc_type, str))
        return RawCandidate(
            page_id=page_id if page_ok else None, page_name=page_name if page_ok else None,
            account_id=ns(acc_id) if complete else None, username=username if complete else None,
            account_type=acc_type if complete else None,
            capabilities={k: bool(v) for k, v in caps.items() if isinstance(k, str)},
            page_token=token if complete else None, complete=complete,
        )

    def get_account(self, *, token: str, account_id: str) -> AccountInfo:
        body = self._call("GET", f"/sim-graph/accounts/{un_ns(account_id)}", token=token)
        acc, username, acc_type = body.get("id"), body.get("username"), body.get("account_type")
        if not isinstance(acc, str) or ns(acc) != account_id:
            raise ProviderError("malformed")
        return AccountInfo(account_id=account_id, username=username if isinstance(username, str) else None,
                           account_type=acc_type if isinstance(acc_type, str) else None)

    def refresh(self, *, token: str) -> TokenGrant:
        return self._grant(self._call("POST", "/oauth/token", token=token, data={
            "grant_type": "sim_refresh", "client_id": self._client_id,
            "client_secret": self._client_secret}))

    def revoke(self, *, token: str) -> None:
        self._call("POST", "/oauth/revoke", token=token)
