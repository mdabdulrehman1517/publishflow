"""Process loops for the sweep, relay and watchdog services (one role per Compose service).

Never crash-loop on configuration: while ``Settings.dispatch_config_problem()`` names a problem (dispatch
off, provider disabled, broker missing...) or the schema is not at the expected head, the process stays
up, heartbeats ``idle:<reason>`` and does nothing. Errors (database or broker down) are logged by class
only and retried with a bounded backoff.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time

from ..db import get_sessionmaker
from ..settings import get_settings
from . import health

log = logging.getLogger("flipos.dispatch.loop")


def _interval(role: str) -> float:
    s = get_settings()
    return {"sweep": s.dispatch_sweep_interval, "relay": s.dispatch_relay_interval,
            "watchdog": s.dispatch_watchdog_interval}[role]


def _step(role: str, factory) -> dict:
    if role == "sweep":
        from .sweep import sweep_once
        return sweep_once(factory).as_dict()
    if role == "relay":
        from .celery_app import sender
        from .relay import relay_once
        return relay_once(factory, sender).as_dict()
    from .watchdog import recover_once
    out = recover_once(factory).as_dict()
    out.update(_connection_health(factory))
    return out


_last_health = {"at": 0.0}


def _connection_health(factory) -> dict:
    """Periodic simulated connection health (Prompt 2 service), from the watchdog process."""
    s = get_settings()
    if time.monotonic() - _last_health["at"] < s.dispatch_health_interval:
        return {}
    _last_health["at"] = time.monotonic()
    from .connhealth import run_once
    return {"health": run_once(factory)}


def run(role: str, stop: threading.Event | None = None, max_iterations: int | None = None) -> None:
    stop = stop or threading.Event()
    factory = get_sessionmaker()
    failures, n = 0, 0
    while not stop.is_set() and (max_iterations is None or n < max_iterations):
        n += 1
        problem = get_settings().dispatch_config_problem()
        try:
            with factory() as db:
                ready = health.schema_ready(db)
            if problem or not ready:
                health.beat(factory, role, f"idle:{problem or 'schema_not_at_head'}")
                stop.wait(max(2.0, _interval(role)))
                continue
            out = _step(role, factory)
            health.beat(factory, role, "running", out)
            failures = 0
        except Exception as e:
            failures += 1
            log.warning("dispatch %s step failed error=%s consecutive=%d", role, type(e).__name__, failures)
            with contextlib.suppress(Exception):
                health.beat(factory, role, f"degraded:{type(e).__name__}"[:40])
            stop.wait(min(30.0, _interval(role) * (2 ** min(failures, 5))))
            continue
        stop.wait(_interval(role))
