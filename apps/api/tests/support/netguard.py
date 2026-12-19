"""Blocks and records any DNS lookup for a non-local host during the test run.

The simulator is reached in-process (Starlette TestClient: no sockets), and PostgreSQL is reached by
libpq's own resolver, so the only Python-level lookups that could happen are accidental outbound
provider calls. Those raise and are recorded so tests can assert that none occurred.
"""

from __future__ import annotations

import socket

ALLOWED = {"localhost", "127.0.0.1", "::1", "db", "testserver"}
blocked: list[str] = []
_real = socket.getaddrinfo


class ExternalNetworkBlocked(OSError):
    pass


def _guarded(host, *args, **kwargs):
    h = host.decode() if isinstance(host, bytes) else str(host)
    if h not in ALLOWED:
        blocked.append(h)
        raise ExternalNetworkBlocked(f"test run blocked DNS lookup for {h!r}")
    return _real(host, *args, **kwargs)


def install() -> None:
    socket.getaddrinfo = _guarded
