"""LIVE adapter: Meta Facebook Login for an Instagram professional account linked to a Facebook Page.

Contract read from Meta's developer documentation on 2026-12-21 (docs/instagram/live-meta.md lists the pages).
It has NOT been exercised against Meta: tests use a mock transport. Instagram Login (another host, other scopes,
other tokens) is deliberately not mixed in here.

Safety:
- One fixed host, ``https://graph.facebook.com``; no redirects, no retries, no environment proxies. A ``next``
  paging URL in a response is never followed: only its opaque cursor is reused.
- Tokens travel in the Authorization header with ``appsecret_proof``. The two documented exceptions are the token
  exchanges and ``debug_token``, whose parameters are query parameters; logredact strips them from log lines.
- Unknown is never guessed: the API says an account is professional, not Business or Creator, so the stored type is
  ``PROFESSIONAL``.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx

from .base import AccountInfo, CandidatePage, ProviderError, RawCandidate, TokenGrant
from .simulated import AllowlistTransport, EgressBlocked

GRAPH_ORIGIN = "https://graph.facebook.com"
DIALOG_ORIGIN = "https://www.facebook.com"
REQUESTED_SCOPES = ("instagram_basic", "instagram_content_publish", "pages_show_list", "pages_read_engagement")
# Page tasks that allow publishing on the linked account.
PUBLISH_TASKS = frozenset({"CREATE_CONTENT", "MANAGE"})
_ID = re.compile(r"^[0-9]{1,30}$")
_AUTH_CODES = frozenset({102, 190})
_RATE_CODES = frozenset({1, 2, 4, 17, 32, 341, 613})   # temporary or throttled: never proof of revocation


def appsecret_proof(token: str, app_secret: str) -> str:
    return hmac.new(app_secret.encode(), token.encode(), hashlib.sha256).hexdigest()


def http_client(*, timeout: float, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(base_url=GRAPH_ORIGIN, timeout=httpx.Timeout(timeout), follow_redirects=False, trust_env=False,
                        transport=AllowlistTransport(transport or httpx.HTTPTransport(retries=0), GRAPH_ORIGIN))


def _expiry(v: object) -> datetime | None:
    """Unix seconds; 0 or absent means the provider states no expiry. Nothing is invented."""
    if v is None or v == 0:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ProviderError("malformed")
    return datetime.fromtimestamp(v, UTC)


class FacebookLoginAdapter:
    name = "meta-facebook-login"
    environment = "live"
    login_product = "facebook-login"
    requested_scopes = REQUESTED_SCOPES
    required_scopes = frozenset(REQUESTED_SCOPES)
    supports_pkce = False      # not documented for this flow; the single-use state and the app secret protect it
    supports_refresh = False   # long-lived user tokens are replaced by a new sign-in; Page tokens do not expire

    def __init__(self, *, http: httpx.Client, app_id: str, app_secret: str, version: str,
                 stories_enabled: bool = False) -> None:
        self._http, self._app_id, self._app_secret, self._v = http, app_id, app_secret, version
        self._stories = stories_enabled   # an operator confirmed Business accounts (the API does not say)

    # --- transport -----------------------------------------------------------------------------
    def _get(self, path: str, params: dict, *, token: str | None = None, exchange: bool = False) -> dict:
        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
            params = {**params, "appsecret_proof": appsecret_proof(token, self._app_secret)}
        try:
            r = self._http.get(f"/{self._v}{path}", headers=headers, params=params)
        except EgressBlocked:
            raise ProviderError("config") from None
        except httpx.TimeoutException:
            raise ProviderError("timeout") from None
        except httpx.TransportError:
            raise ProviderError("upstream_unavailable") from None
        if r.status_code >= 500 or r.status_code == 429:
            raise ProviderError("upstream_unavailable", r.status_code)
        try:
            body = r.json()
        except ValueError:
            raise ProviderError("malformed", r.status_code) from None
        if not isinstance(body, dict):
            raise ProviderError("malformed", r.status_code)
        if r.status_code != 200 or "error" in body:
            err = body.get("error")
            code = err.get("code") if isinstance(err, dict) else None
            if code in _RATE_CODES:
                raise ProviderError("upstream_unavailable", r.status_code)
            if exchange:
                raise ProviderError("config" if code == 101 else "invalid_grant", r.status_code)
            # 190/102: token invalid. 10 and 200-299: a permission was not granted or was removed.
            if code in _AUTH_CODES or code == 10 or (isinstance(code, int) and 200 <= code <= 299):
                raise ProviderError("auth_revoked", r.status_code)
            raise ProviderError("malformed", r.status_code)
        return body

    def _token_from(self, body: dict) -> str:
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise ProviderError("malformed")
        return token

    def _inspect(self, token: str) -> dict:
        """What Meta says about a token: ours, valid, whose, which permissions, until when."""
        data = self._get("/debug_token", {"input_token": token,
                                          "access_token": f"{self._app_id}|{self._app_secret}"}).get("data")
        if not isinstance(data, dict) or not isinstance(data.get("scopes"), list):
            raise ProviderError("auth_revoked" if isinstance(data, dict) and data.get("is_valid") is False else "malformed")
        if data.get("is_valid") is not True:
            raise ProviderError("auth_revoked")
        if str(data.get("app_id")) != self._app_id:
            raise ProviderError("malformed")   # a token issued to another app is never accepted
        return data

    def check_app(self) -> None:
        """Does Meta accept this app id and secret together? Used only by ``flipos meta-check``; the app token in
        the answer is discarded."""
        self._token_from(self._get("/oauth/access_token", {
            "client_id": self._app_id, "client_secret": self._app_secret, "grant_type": "client_credentials"},
            exchange=True))

    # --- contract ------------------------------------------------------------------------------
    def authorization_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        q = urlencode({"client_id": self._app_id, "redirect_uri": redirect_uri, "state": state,
                       "response_type": "code", "scope": ",".join(self.requested_scopes), "auth_type": "rerequest"})
        return f"{DIALOG_ORIGIN}/{self._v}/dialog/oauth?{q}"

    def sign_in_url(self, *, state: str, redirect_uri: str) -> str:
        """Signing a person in to PublishFlow: their public profile and nothing else."""
        q = urlencode({"client_id": self._app_id, "redirect_uri": redirect_uri, "state": state,
                       "response_type": "code", "scope": "public_profile"})
        return f"{DIALOG_ORIGIN}/{self._v}/dialog/oauth?{q}"

    def sign_in_identity(self, *, code: str, redirect_uri: str) -> tuple[str, str]:
        """(user id, name) of the person who signed in. The token is used here and dropped."""
        token = self._token_from(self._get("/oauth/access_token", {
            "client_id": self._app_id, "client_secret": self._app_secret, "redirect_uri": redirect_uri, "code": code},
            exchange=True))
        user = self._inspect(token).get("user_id")
        me = self._get("/me", {"fields": "id,name"}, token=token)
        if not isinstance(user, str) or not _ID.match(user) or me.get("id") != user:
            raise ProviderError("malformed")
        name = me.get("name")
        return user, name.strip() if isinstance(name, str) else ""

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenGrant:
        short = self._token_from(self._get("/oauth/access_token", {
            "client_id": self._app_id, "client_secret": self._app_secret, "redirect_uri": redirect_uri, "code": code},
            exchange=True))
        token = self._token_from(self._get("/oauth/access_token", {
            "grant_type": "fb_exchange_token", "client_id": self._app_id, "client_secret": self._app_secret,
            "fb_exchange_token": short}, exchange=True))
        data = self._inspect(token)
        user = data.get("user_id")
        if not isinstance(user, str) or not _ID.match(user):
            raise ProviderError("malformed")
        return TokenGrant(access_token=token, token_class="user", provider_user_id=user,
                          granted_scopes=frozenset(s for s in data["scopes"] if isinstance(s, str)),
                          expires_at=_expiry(data.get("expires_at")),
                          data_access_expires_at=_expiry(data.get("data_access_expires_at")))

    def list_candidates(self, *, user_token: str, cursor: str | None) -> CandidatePage:
        body = self._get("/me/accounts", {
            "fields": "id,name,access_token,tasks,instagram_business_account{id,username}", "limit": "50",
            **({"after": cursor} if cursor else {})}, token=user_token)
        data, paging = body.get("data"), body.get("paging") or {}
        if not isinstance(data, list) or not isinstance(paging, dict):
            raise ProviderError("malformed")
        nxt = None
        if paging.get("next"):       # its URL is never followed, only the cursor is used
            nxt = (paging.get("cursors") or {}).get("after")
            if not isinstance(nxt, str) or not nxt:
                raise ProviderError("malformed")
        return CandidatePage(items=[self._candidate(it) for it in data], next_cursor=nxt)

    def _candidate(self, item: object) -> RawCandidate:
        bad = RawCandidate(None, None, None, None, None, {}, complete=False)
        if not isinstance(item, dict):
            return bad
        page_id, name, ig = item.get("id"), item.get("name"), item.get("instagram_business_account")
        if not isinstance(page_id, str) or not _ID.match(page_id) or not isinstance(name, str):
            return bad
        if ig is None:
            return RawCandidate(page_id, name, None, None, None, {})
        ig_id = ig.get("id") if isinstance(ig, dict) else None
        token = item.get("access_token")
        if not isinstance(ig_id, str) or not _ID.match(ig_id) or not isinstance(token, str) or not token:
            return bad
        tasks = item.get("tasks")
        can_publish = isinstance(tasks, list) and bool(PUBLISH_TASKS & {t for t in tasks if isinstance(t, str)})
        username = ig.get("username")
        return RawCandidate(page_id=page_id, page_name=name, account_id=ig_id,
                            username=username if isinstance(username, str) else None, account_type="PROFESSIONAL",
                            capabilities={"feed_image": can_publish, "story": can_publish and self._stories}, page_token=token)

    def get_account(self, *, token: str, account_id: str) -> AccountInfo:
        """Used before every connection is stored and by the health check: the token must still be valid, still
        ours, still carry every required permission, and still read exactly this account."""
        if not _ID.match(account_id):
            raise ProviderError("config")    # a simulated or placeholder id must never reach Meta
        data = self._inspect(token)
        if not self.required_scopes <= set(data["scopes"]):
            raise ProviderError("auth_revoked")
        body = self._get(f"/{account_id}", {"fields": "id,username"}, token=token)
        if body.get("id") != account_id:
            raise ProviderError("malformed")
        username = body.get("username")
        return AccountInfo(account_id=account_id, username=username if isinstance(username, str) else None,
                           account_type="PROFESSIONAL")

    def refresh(self, *, token: str) -> TokenGrant:
        raise ProviderError("config")

    def revoke(self, *, token: str) -> None:
        """Deliberately does nothing at the provider. Meta only offers removing ALL of the person's permissions for
        this app, which would silently break every other client that the same person connected. Disconnecting
        deletes our stored tokens; the person can remove the app in their Facebook settings."""
