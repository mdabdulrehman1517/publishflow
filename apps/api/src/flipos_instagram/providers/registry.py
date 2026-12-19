"""Chooses the provider adapter from configuration. No adapter exists in disabled mode, so no
provider code path (and no HTTP client) can run. The live Meta adapter is not enabled in this phase;
Settings already refuses INSTAGRAM_PROVIDER_MODE=live at startup, and this is a second guard."""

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
    if s.instagram_provider_mode != "simulated":
        raise ProviderDisabled()  # live: refused (see module docstring)
    if _override is not None:
        return _override
    with _lock:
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
