"""Chooses the provider adapter from configuration. No adapter exists in disabled mode, so no
provider code path (and no HTTP client) can run. Live mode builds only the Meta Facebook Login adapter; the
simulator adapter can never be constructed in it (or in production, where Settings refuses the mode)."""

from __future__ import annotations

import threading

import httpx

from ..settings import get_settings
from .base import InstagramProviderAdapter, ProviderError
from .simulated import AllowlistTransport, SimulatedFacebookLoginAdapter

_lock = threading.Lock()
_override: InstagramProviderAdapter | None = None
_cached: InstagramProviderAdapter | None = None


class ProviderDisabled(Exception):
    pass


def set_adapter_override(adapter: InstagramProviderAdapter | None) -> None:
    """Used by tests and the simulator-backed integration harness only."""
    global _override, _cached
    with _lock:
        _override, _cached = adapter, None


def get_adapter() -> InstagramProviderAdapter:
    global _cached
    s = get_settings()
    if s.instagram_provider_mode == "disabled":
        raise ProviderDisabled()
    if _override is not None:
        if _override.environment != s.instagram_provider_mode:
            raise ProviderDisabled()   # never serve one environment's adapter in the other's mode
        return _override
    with _lock:
        if _cached is not None and _cached.environment != s.instagram_provider_mode:
            _cached = None
        if _cached is None and s.instagram_provider_mode == "live":
            if s.meta_problems():
                raise ProviderError("config")
            from .facebook import FacebookLoginAdapter, http_client
            _cached = FacebookLoginAdapter(
                http=http_client(timeout=s.provider_http_timeout_seconds), app_id=(s.meta_app_id or "").strip(),
                app_secret=s.meta_app_secret.get_secret_value().strip(), version=s.publish_graph_version,
                stories_enabled=s.instagram_stories_enabled)
        if _cached is None:
            if s.sim_client_secret is None or not s.sim_client_secret.get_secret_value():
                raise ProviderError("config")
            http = httpx.Client(
                base_url=s.sim_internal_url,
                timeout=httpx.Timeout(s.provider_http_timeout_seconds),
                follow_redirects=False,
                transport=AllowlistTransport(httpx.HTTPTransport(retries=0), s.sim_internal_url),
            )
            _cached = SimulatedFacebookLoginAdapter(
                http=http, public_url=s.sim_public_url, client_id=s.sim_client_id,
                client_secret=s.sim_client_secret.get_secret_value())
        return _cached
