"""``flipos`` command line: wait-for-db, migrate, seed-dev, check-config, connection-health,
connection-renew, rotate-token-keys, purge-oauth-attempts.

Nothing here prints secrets. ``seed-dev`` refuses to run outside APP_ENV=development.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
import time

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .settings import get_settings

MIGRATION_LOCK_ID = 727_001  # pg advisory lock so concurrent starters never run migrations twice


def _alembic_config():
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(get_settings().migrations_dir))
    return cfg


def wait_for_db(timeout: float, interval: float = 1.0) -> int:
    from .db import make_engine

    engine = make_engine()
    deadline = time.monotonic() + timeout
    last = "unknown"
    while True:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            print("database: reachable")
            return 0
        except Exception as exc:
            last = type(exc).__name__
            if time.monotonic() >= deadline:
                print(f"database: NOT reachable after {timeout:.0f}s ({last}). "
                      "Check DATABASE_URL, that the db container is healthy, and the README troubleshooting.",
                      file=sys.stderr)
                return 1
            time.sleep(interval)


def migrate() -> int:
    from alembic import command

    from .db import make_engine

    engine = make_engine()
    with engine.connect() as lock_conn:
        lock_conn.execute(text("SELECT pg_advisory_lock(:i)"), {"i": MIGRATION_LOCK_ID})
        try:
            command.upgrade(_alembic_config(), "head")
        finally:
            lock_conn.execute(text("SELECT pg_advisory_unlock(:i)"), {"i": MIGRATION_LOCK_ID})
            lock_conn.commit()
    print("migrations: at head")
    return 0


SEED_CLIENTS = (
    # slug, name, timezone, requires_approval, local user's role
    ("acme-coffee-demo", "Acme Coffee (synthetic)", "America/New_York", False, "admin"),
    ("birch-studio-demo", "Birch Studio (synthetic)", "Europe/London", True, "editor"),
)


def seed_dev() -> int:
    """Idempotent. Never overwrites an existing password, never touches drafts."""
    from .db import get_sessionmaker
    from .models import ClientAccount, InstagramConnection, Membership, User
    from .security import MIN_PASSWORD_LENGTH, hash_password

    s = get_settings()
    if s.environment != "development":
        print("seed-dev refused: APP_ENV is not 'development'.", file=sys.stderr)
        return 2
    email = s.local_user_email.strip().lower()
    created = {"user": 0, "clients": 0, "memberships": 0, "connections": 0}
    with get_sessionmaker()() as db:
        user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if user is None:
            pw = s.local_user_password.get_secret_value() if s.local_user_password else ""
            if len(pw) < MIN_PASSWORD_LENGTH:
                print(f"seed-dev: LOCAL_USER_PASSWORD (>= {MIN_PASSWORD_LENGTH} chars) is not set. "
                      "Run scripts/bootstrap-env.sh first.", file=sys.stderr)
                return 1
            user = User(email=email, display_name="Local Operator (synthetic)",
                        password_hash=hash_password(pw))
            db.add(user)
            db.flush()
            created["user"] = 1
        for slug, name, tz, approval, role in SEED_CLIENTS:
            client = db.execute(select(ClientAccount).where(ClientAccount.slug == slug)).scalar_one_or_none()
            if client is None:
                client = ClientAccount(slug=slug, name=name, timezone=tz, requires_approval=approval)
                db.add(client)
                db.flush()
                created["clients"] += 1
            res = db.execute(
                pg_insert(Membership).values(user_id=user.id, client_id=client.id, role=role)
                .on_conflict_do_nothing(constraint="uq_memberships_user_id_client_id")
                .returning(Membership.id)
            ).scalar_one_or_none()
            created["memberships"] += 1 if res else 0
            res = db.execute(
                pg_insert(InstagramConnection).values(
                    client_id=client.id, provider_account_id=f"synthetic-{slug}",
                    display_username=f"{slug}_synthetic", status="SYNTHETIC")
                .on_conflict_do_nothing(constraint="uq_instagram_connections_client_id_provider")
                .returning(InstagramConnection.id)
            ).scalar_one_or_none()
            created["connections"] += 1 if res else 0
        db.commit()
    print(f"seed-dev ok: created {created} (0 everywhere means it was already seeded)")
    return 0


def check_config() -> int:
    from sqlalchemy.engine import make_url

    from .services.crypto import TokenKeyUnavailable, get_key_ring

    s = get_settings()
    u = make_url(s.database_url)
    try:
        ring = get_key_ring()
        keys = f"ok (active={ring.active}, configured={sorted(ring.keys)})"
    except TokenKeyUnavailable as exc:
        keys = f"UNAVAILABLE ({exc}); connection operations will fail closed"
    print(f"config ok: env={s.environment} cors_origins={s.cors_origins} "
          f"live_publishing={s.live_publishing_enabled}")
    print(f"database target: host={u.host} port={u.port} db={u.database} user={u.username}")  # no password
    print(f"instagram provider: mode={s.instagram_provider_mode} public_web_origin={s.public_web_origin} "
          f"sim_public_url={s.sim_public_url if s.provider_enabled else '-'}")
    print(f"token encryption keys: {keys}")
    from .media.storage import storage_status

    backend, state = storage_status()
    print(f"media storage: backend={backend} status={state} "  # never prints keys, paths of secrets or endpoints
          f"limits(image={s.media_max_image_bytes} video={s.media_max_video_bytes} quota={s.media_client_quota_bytes})")
    broker = "configured" if s.dispatch_broker_url else "not configured"   # never the URL or password
    print(f"dispatch: enabled={s.dispatch_enabled} state={s.dispatch_config_problem() or 'ready'} broker={broker} "
          f"prefix={s.dispatch_broker_prefix} queue={s.dispatch_queue} grace_s={s.dispatch_late_grace_seconds} "
          f"leads_s(image={s.dispatch_prepare_lead_image} carousel={s.dispatch_prepare_lead_carousel} "
          f"video={s.dispatch_prepare_lead_video}) fault_injection={s.dispatch_fault_injection}")
    return 0


def _client_id_for(db, slug: str):
    from .models import ClientAccount

    c = db.execute(select(ClientAccount).where(ClientAccount.slug == slug)).scalar_one_or_none()
    if c is None:
        print(f"no client with slug {slug!r}", file=sys.stderr)
    return c.id if c else None


def connection_health(slug: str) -> int:
    """On-demand check (scheduled checks arrive with the worker phase)."""
    from .db import get_sessionmaker
    from .errors import AppError
    from .services import connections as svc

    with get_sessionmaker()() as db:
        cid = _client_id_for(db, slug)
        if cid is None:
            return 2
        try:
            r = svc.check_health(db, cid, None)
        except AppError as e:
            print(f"health: {e.code.value}: {e.message}", file=sys.stderr)
            return 1
    print(f"health: {r.status} after {r.attempts} attempt(s); connection status={r.connection.status} "
          f"generation={r.connection.generation}")
    return 0 if r.status == "ok" else 3


def connection_renew(slug: str) -> int:
    from .db import get_sessionmaker
    from .errors import AppError
    from .services import connections as svc

    with get_sessionmaker()() as db:
        cid = _client_id_for(db, slug)
        if cid is None:
            return 2
        try:
            ok = svc.renew(db, cid)
        except AppError as e:
            print(f"renew: {e.code.value}: {e.message}", file=sys.stderr)
            return 1
    print("renew: stored a refreshed credential" if ok else "renew: nothing renewed (unsupported, not "
          "connected, or the connection changed meanwhile)")
    return 0 if ok else 3


def rotate_token_keys() -> int:
    from .db import get_sessionmaker
    from .services import connections as svc
    from .services.crypto import TokenDecryptError, TokenKeyUnavailable

    with get_sessionmaker()() as db:
        try:
            counts = svc.rotate_token_keys(db)
        except (TokenKeyUnavailable, TokenDecryptError) as exc:
            db.rollback()
            print(f"rotate: aborted, nothing changed: {exc}", file=sys.stderr)
            return 1
    print(f"rotate: re-encrypted {counts}")
    return 0


def purge_oauth_attempts() -> int:
    from .db import get_sessionmaker
    from .services import connections as svc

    with get_sessionmaker()() as db:
        n = svc.purge_expired_attempts(db)
        db.commit()
    print(f"purge: expired {n} open attempt(s) and deleted their temporary secrets")
    return 0


def media_worker() -> int:
    import logging

    from .logredact import install
    from .media import worker

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install()
    worker.run_forever()
    return 0


def media_cleanup(apply: bool, scopes: list[str] | None, client: str | None, grace_hours: float | None,
                  retention_days: float | None) -> int:
    from .db import get_sessionmaker
    from .media import cleanup
    from .media import storage as st

    try:
        storage = st.get_storage()
    except st.StorageError as exc:
        print(f"cleanup: storage unavailable ({type(exc).__name__}); nothing changed", file=sys.stderr)
        return 1
    with get_sessionmaker()() as db:
        cid = _client_id_for(db, client) if client else None
        if client and cid is None:
            return 1
        report = cleanup.run(db, storage, dry_run=not apply, scopes=tuple(scopes or cleanup.SCOPES),
                             client_id=cid, grace_hours=grace_hours, retention_days=retention_days)
    for line in report.lines():
        print(line)
    return 0


# ------------------------------------------------------------------------------------- Prompt 5: dispatch
def _dispatch_logging() -> None:
    import logging

    from .logredact import install

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install()


def dispatch_loop(role: str) -> int:
    """sweep | relay | watchdog. Stays up and idles (heartbeat ``idle:<reason>``) while dispatch is off
    or misconfigured, so Compose never restart-loops on configuration."""
    import signal
    import threading

    from .dispatch import loop

    _dispatch_logging()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    loop.run(role, stop)
    return 0


def dispatch_worker(concurrency: int, pool: str) -> int:
    """Celery consumer. While dispatch is off/misconfigured it does NOT start Celery (nothing to consume,
    and no broker credentials are needed); it heartbeats ``idle:<reason>`` instead."""
    import signal
    import threading

    from .db import get_sessionmaker
    from .dispatch import health

    _dispatch_logging()
    s = get_settings()
    problem = s.dispatch_config_problem()
    if problem:
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        factory = get_sessionmaker()
        while not stop.is_set():
            with contextlib.suppress(Exception):
                health.beat(factory, "worker", f"idle:{problem}")
            stop.wait(5)
        return 0
    from .dispatch.celery_app import get_app

    get_app().worker_main(["worker", "--loglevel=INFO", f"--concurrency={concurrency}", f"--pool={pool}",
                           "-Q", s.dispatch_queue, "--without-gossip", "--without-mingle", "--without-heartbeat",
                           "-n", "dispatch@%h"])
    return 0


def dispatch_status(slug: str | None) -> int:
    import json

    from .db import get_sessionmaker
    from .dispatch import health

    with get_sessionmaker()() as db:
        cid = _client_id_for(db, slug) if slug else None
        if slug and cid is None:
            return 2
        out = health.summary(db, cid)
    print(json.dumps(out, indent=2, default=str, sort_keys=True))
    return 0


def dispatch_pause_cmd(resume: bool, is_global: bool, slug: str | None, account: str | None,
                       reason: str | None) -> int:
    """Privileged operator command (shell access to the API container). The only way to pause GLOBALLY."""
    from .db import get_sessionmaker
    from .dispatch import pause as pause_svc
    from .models import InstagramConnection

    if is_global == bool(slug):
        print("choose exactly one of --global or --client", file=sys.stderr)
        return 2
    with get_sessionmaker()() as db:
        cid, env, scope = None, None, "GLOBAL"
        if slug:
            cid = _client_id_for(db, slug)
            if cid is None:
                return 2
            scope = "ACCOUNT" if account else "CLIENT"
            if account:
                env = db.execute(select(InstagramConnection.environment).where(
                    InstagramConnection.client_id == cid,
                    InstagramConnection.provider_account_id == account).limit(1)).scalar_one_or_none()
                if env is None:
                    print("no such account for that client", file=sys.stderr)
                    return 2
        if resume:
            n = pause_svc.resume(db, scope=scope, client_id=cid, environment=env, account_id=account,
                                 actor_user_id=None, via="cli")
            db.commit()
            print(f"resume: released {n} active {scope.lower()} pause(s)")
        else:
            row, created = pause_svc.pause(db, scope=scope, client_id=cid, environment=env, account_id=account,
                                           reason=reason, actor_user_id=None, via="cli")
            db.commit()
            print(f"pause: {scope.lower()} pause {'created' if created else 'already active'} since "
                  f"{row.created_at.isoformat()}")
    return 0


def dispatch_health(component: str, max_age: float) -> int:
    """Compose healthcheck: exit 0 when this container's component wrote a heartbeat recently (also
    while idle because dispatch is off: idle is healthy, not a crash)."""
    from .db import get_sessionmaker
    from .dispatch import health

    try:
        with get_sessionmaker()() as db:
            return 0 if health.component_ok(db, component, max_age) else 1
    except Exception:
        return 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="flipos")
    sub = p.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wait-for-db")
    w.add_argument("--timeout", type=float, default=60)
    sub.add_parser("migrate")
    sub.add_parser("seed-dev")
    sub.add_parser("check-config")
    for name in ("connection-health", "connection-renew"):
        sp = sub.add_parser(name)
        sp.add_argument("--client", required=True, help="client slug")
    sub.add_parser("rotate-token-keys")
    sub.add_parser("purge-oauth-attempts")
    sub.add_parser("media-worker", help="run the media verification worker (Compose service media-worker)")
    c = sub.add_parser("media-cleanup", help="dry-run by default; --apply deletes")
    c.add_argument("--apply", action="store_true")
    c.add_argument("--scope", action="append", choices=["uploads", "staging", "snapshots", "orphans", "cancelled"])
    c.add_argument("--client", help="client slug")
    c.add_argument("--grace-hours", type=float)
    c.add_argument("--retention-days", type=float)
    dl = sub.add_parser("dispatch-loop", help="run one dispatch role (Compose services dispatch-*)")
    dl.add_argument("--role", required=True, choices=["sweep", "relay", "watchdog"])
    dw = sub.add_parser("dispatch-worker", help="run the Celery dispatch consumer")
    dw.add_argument("--concurrency", type=int, default=2)
    dw.add_argument("--pool", default="prefork", choices=["prefork", "solo", "threads"])
    ds = sub.add_parser("dispatch-status", help="backlog, pauses and component health (no secrets)")
    ds.add_argument("--client", help="client slug (default: all clients)")
    for name in ("dispatch-pause", "dispatch-resume"):
        dp = sub.add_parser(name)
        dp.add_argument("--global", dest="is_global", action="store_true")
        dp.add_argument("--client", help="client slug")
        dp.add_argument("--account", help="provider account id (with --client)")
        if name == "dispatch-pause":
            dp.add_argument("--reason")
    dh = sub.add_parser("dispatch-health", help="container healthcheck from heartbeats")
    dh.add_argument("--component", required=True, choices=["sweep", "relay", "watchdog", "worker"])
    dh.add_argument("--max-age", type=float, default=30)
    args = p.parse_args(argv)
    return {
        "wait-for-db": lambda: wait_for_db(args.timeout),
        "migrate": migrate,
        "seed-dev": seed_dev,
        "check-config": check_config,
        "connection-health": lambda: connection_health(args.client),
        "connection-renew": lambda: connection_renew(args.client),
        "rotate-token-keys": rotate_token_keys,
        "purge-oauth-attempts": purge_oauth_attempts,
        "media-worker": media_worker,
        "media-cleanup": lambda: media_cleanup(args.apply, args.scope, args.client, args.grace_hours,
                                               args.retention_days),
        "dispatch-loop": lambda: dispatch_loop(args.role),
        "dispatch-worker": lambda: dispatch_worker(args.concurrency, args.pool),
        "dispatch-status": lambda: dispatch_status(args.client),
        "dispatch-pause": lambda: dispatch_pause_cmd(False, args.is_global, args.client, args.account, args.reason),
        "dispatch-resume": lambda: dispatch_pause_cmd(True, args.is_global, args.client, args.account, None),
        "dispatch-health": lambda: dispatch_health(args.component, args.max_age),
    }[args.cmd]()


if __name__ == "__main__":
    sys.exit(main())
