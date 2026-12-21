"""Start-up for hosts that run one container per service (Railway). ``flipos start`` reads FLIPOS_ROLE:

  api      update the database, then serve the API on PORT
  workers  every background process of compose.production.yaml in one container, plus /health/ready on PORT

Both listen on IPv4 and IPv6: such a host's private network may offer only one of them. If one background process
ends, the whole container ends, so that the host restarts it: a missing process is never hidden by the others.
"""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WORKERS: tuple[tuple[str, ...], ...] = (
    ("media-worker",),
    ("dispatch-loop", "--role", "sweep"),
    ("dispatch-loop", "--role", "relay"),
    ("dispatch-loop", "--role", "watchdog"),
    ("dispatch-worker", "--concurrency", "1", "--pool", "prefork"),   # small hosts: one post at a time
)
STOP_SECONDS = 25


def _port(default: int = 8000) -> int:
    return int(os.environ.get("PORT") or default)


def listen(port: int) -> socket.socket:
    if socket.has_dualstack_ipv6():
        return socket.create_server(("", port), family=socket.AF_INET6, dualstack_ipv6=True, backlog=2048)
    return socket.create_server(("", port), backlog=2048)


def first_admin() -> int:
    """Hosts without a shell: create the first client and administrator from FIRST_ADMIN_EMAIL, FIRST_ADMIN_PASSWORD and
    FIRST_CLIENT_NAME. Only while there is no user at all, so later changes of these settings do nothing."""
    from sqlalchemy import select

    from .cli import create_admin, create_client
    from .db import get_sessionmaker
    from .models import User

    env = os.environ
    email, password, client = (env.get(f"FIRST_{k}", "").strip() for k in ("ADMIN_EMAIL", "ADMIN_PASSWORD", "CLIENT_NAME"))
    if not (email and password and client):
        return 0
    with get_sessionmaker()() as db:
        if db.execute(select(User.id).limit(1)).first():
            return 0
    slug = re.sub(r"[^a-z0-9]+", "-", client.lower()).strip("-")
    return (create_client(slug, client, env.get("FIRST_CLIENT_TIMEZONE", "UTC"), False)
            or create_admin(email, env.get("FIRST_ADMIN_NAME", ""), [slug], "admin", password))


def serve() -> int:
    import uvicorn

    from .cli import migrate, wait_for_db

    if wait_for_db(60) or migrate() or first_admin():
        return 1
    # Reachable only from the web service and the host's health check, so forwarded headers are trusted.
    config = uvicorn.Config("flipos_instagram.main:app", proxy_headers=True, forwarded_allow_ips="*", access_log=False,
                            timeout_graceful_shutdown=STOP_SECONDS)
    uvicorn.Server(config).run(sockets=[listen(_port())])
    return 0


def _health_server(ready) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == "/health/ready" and ready()
            self.send_response(200 if ok else 503)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("", 0), Handler, bind_and_activate=False)
    server.socket.close()
    server.socket = listen(_port())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def supervise(commands: list[list[str]], stop: threading.Event, on_start=None) -> int:
    """Run the commands until ``stop`` is set (0) or one of them ends by itself (1). Always stops the rest."""
    children = [subprocess.Popen(c) for c in commands]
    if on_start:
        on_start(children)
    ended = None
    while not stop.wait(0.5):
        ended = next((c for c in children if c.poll() is not None), None)
        if ended:
            print(f"workers: '{' '.join(ended.args[1:])}' ended with code {ended.returncode}; stopping", file=sys.stderr,
                  flush=True)
            break
    for c in children:
        if c.poll() is None:
            c.terminate()
    deadline = time.monotonic() + STOP_SECONDS
    for c in children:
        try:
            c.wait(max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            c.kill()
            c.wait()
    return 1 if ended else 0


def workers() -> int:
    from .cli import wait_for_db
    from .db import get_sessionmaker
    from .dispatch.health import schema_ready

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    children: list[subprocess.Popen] = []
    server = _health_server(lambda: bool(children) and all(c.poll() is None for c in children))
    try:
        if wait_for_db(60):
            return 1
        while not stop.is_set():          # the api service updates the database
            with get_sessionmaker()() as db:
                if schema_ready(db):
                    break
            print("workers: waiting for the api service to update the database", flush=True)
            stop.wait(3)
        if stop.is_set():
            return 0
        return supervise([["flipos", *w] for w in WORKERS], stop, children.extend)
    finally:
        server.shutdown()


def start() -> int:
    role = os.environ.get("FLIPOS_ROLE", "")
    if role not in ("api", "workers"):
        print("start: set FLIPOS_ROLE to api or workers", file=sys.stderr)
        return 2
    return serve() if role == "api" else workers()
