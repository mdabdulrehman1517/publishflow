"""Provider-neutral contract for connecting an Instagram professional account.

Everything provider-specific (URLs, parameter names, response shapes, scope names, token lifetimes)
lives in an adapter. Services only see these types. Provider errors carry a fixed ``category`` and a
fixed, safe message: never a provider response body, URL query, or token.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

ErrorCategory = Literal[
    "cancelled",             # the person cancelled or denied consent
    "denied",                # provider refused the authorization request
    "invalid_grant",         # code already used, expired, or PKCE mismatch
    "auth_revoked",          # CONFIRMED: token revoked / expired / permission removed
    "upstream_unavailable",  # 5xx or connection failure (temporary)
    "timeout",               # deadline hit (temporary)
    "malformed",             # response did not match the adapter's contract
    "pagination_loop",       # cursor repeated
    "too_many_pages",        # bound hit
    "config",                # our side is misconfigured
]
TEMPORARY = frozenset({"upstream_unavailable", "timeout"})

SAFE_MESSAGES: dict[str, str] = {
    "cancelled": "Connection was cancelled on the provider's consent screen.",
    "denied": "The provider refused the authorization request.",
    "invalid_grant": "The authorization code was rejected (already used or expired). Start again.",
    "auth_revoked": "The provider says this authorization is no longer valid. Reconnect the account.",
    "upstream_unavailable": "The provider is temporarily unavailable. Try again shortly.",
    "timeout": "The provider did not answer in time. Try again shortly.",
    "malformed": "The provider returned a response this app could not understand. Start again.",
    "pagination_loop": "The provider's account list did not finish (repeating page). Start again.",
    "too_many_pages": "The provider returned more pages than this app reads. Start again.",
    "config": "The provider connection is not configured correctly on this server.",
}


class ProviderError(Exception):
    def __init__(self, category: ErrorCategory, status: int | None = None) -> None:
        self.category = category
        self.status = status
        self.safe_message = SAFE_MESSAGES[category]
        super().__init__(f"provider error: {category}")  # never the provider body

    @property
    def temporary(self) -> bool:
        return self.category in TEMPORARY


@dataclass(frozen=True)
class TokenGrant:
    access_token: str = field(repr=False)
    token_class: str                       # e.g. "user"; adapter-defined, stored as metadata
    provider_user_id: str                  # namespaced, opaque
    granted_scopes: frozenset[str]
    expires_at: datetime | None            # None == UNKNOWN; never invented
    data_access_expires_at: datetime | None


@dataclass(frozen=True)
class RawCandidate:
    """One linked identity found during discovery. ``complete`` is False when required fields were
    missing; such items are counted and hidden, never guessed."""

    page_id: str | None
    page_name: str | None
    account_id: str | None                 # namespaced, opaque (None: Page has no linked account)
    username: str | None
    account_type: str | None               # BUSINESS / CREATOR / PERSONAL / None
    capabilities: dict
    page_token: str | None = field(default=None, repr=False)
    complete: bool = True


@dataclass(frozen=True)
class CandidatePage:
    items: list[RawCandidate]
    next_cursor: str | None


@dataclass(frozen=True)
class AccountInfo:
    account_id: str
    username: str | None
    account_type: str | None


class InstagramProviderAdapter(Protocol):
    name: str                      # provider identifier stored on connections
    environment: str               # "simulated" or "live": separate identity namespaces
    login_product: str             # e.g. "facebook-login (provisional)"
    requested_scopes: tuple[str, ...]
    required_scopes: frozenset[str]
    supports_pkce: bool
    supports_refresh: bool

    def authorization_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str: ...
    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenGrant: ...
    def list_candidates(self, *, user_token: str, cursor: str | None) -> CandidatePage: ...
    def get_account(self, *, token: str, account_id: str) -> AccountInfo: ...
    def refresh(self, *, token: str) -> TokenGrant: ...
    def revoke(self, *, token: str) -> None: ...
