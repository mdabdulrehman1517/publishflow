"""Deterministic fault injection for tests and the isolated demo ONLY.

Unavailable in production: ``Settings`` refuses ``DISPATCH_FAULT_INJECTION=true`` when
``APP_ENV=production``, and ``hit`` re-checks both before reading anything. Rules live in a JSON file
(``DISPATCH_FAULT_FILE``) so separate worker/relay PROCESSES can be steered by a test:

    {"rules": [{"point": "worker.after_claim", "action": "exit", "match": {"step": "PREPARE"}, "times": 1}]}

Points: sweep.after_commit, relay.before_send, relay.after_send, worker.after_claim, worker.prepare,
worker.before_complete. Actions: exit (``os._exit(137)``: no cleanup, like SIGKILL), sleep:<seconds>,
recoverable, permanent. ``match`` keys (post_id, step, action_id) must all equal the context. ``times``
is decremented under an exclusive file lock; 0 or absent = unlimited.
"""

from __future__ import annotations

import fcntl
import json
import os
import time

from ..settings import get_settings


class InjectedRecoverable(Exception):
    code = "injected_recoverable"


class InjectedPermanent(Exception):
    code = "injected_permanent"


def enabled() -> bool:
    s = get_settings()
    return bool(s.dispatch_fault_injection and s.environment != "production" and s.dispatch_fault_file)


def _take(point: str, ctx: dict) -> str | None:
    path = get_settings().dispatch_fault_file
    try:
        fh = open(path, "r+")  # noqa: SIM115 - held open for the lock
    except OSError:
        return None
    with fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            doc = json.load(fh)
        except ValueError:
            return None
        chosen = None
        for rule in doc.get("rules", []):
            if rule.get("point") != point:
                continue
            if any(str(ctx.get(k)) != str(v) for k, v in (rule.get("match") or {}).items()):
                continue
            times = int(rule.get("times") or 0)
            if times < 0:
                continue
            if times > 0:
                rule["times"] = times - 1 if times > 1 else -1
            chosen = str(rule.get("action"))
            break
        if chosen is not None:
            fh.seek(0)
            fh.truncate()
            json.dump(doc, fh)
            fh.flush()
        return chosen


def hit(point: str, **ctx) -> None:
    if not enabled():
        return
    action = _take(point, ctx)
    if action is None:
        return
    if action == "exit":
        os._exit(137)
    if action.startswith("sleep:"):
        time.sleep(float(action.split(":", 1)[1]))
    elif action == "recoverable":
        raise InjectedRecoverable()
    elif action == "permanent":
        raise InjectedPermanent()
