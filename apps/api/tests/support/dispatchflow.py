"""Prompt 5 in-process dispatch harness (real PostgreSQL; no Redis, no Celery).

One controllable instant drives BOTH the scheduling clock (validation) and the dispatcher's database
clock (``dispatch.clock.db_time``), so due/deadline edges can be stepped exactly. The relay "sends" into a
list; ``pump`` hands those exact payloads to ``worker.handle`` (the same function the Celery task runs).
The live tests (test_dispatch_live.py) use real Redis, real Celery workers and real database time instead.
Test support only; never imported by production code.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pydantic import SecretStr
from sqlalchemy import select, text

from flipos_instagram.db import get_sessionmaker
from flipos_instagram.dispatch import clock as dclock
from flipos_instagram.dispatch import relay, sweep, watchdog, worker
from flipos_instagram.models import DispatchAction, DispatchExecution, DispatchOutbox, ScheduledPost
from flipos_instagram.settings import get_settings
from tests.support import schedflow as sf

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


@dataclass
class Rig:
    clock: sf.Clock
    sent: list = field(default_factory=list)       # (payload, message_id) the relay handed to the "broker"
    outcomes: list = field(default_factory=list)
    broker_down: bool = False
    drop: bool = False                             # broker accepts, then loses the message

    @property
    def factory(self):
        return get_sessionmaker()

    def sender(self, payload: dict, message_id: str) -> None:
        if self.broker_down:
            raise ConnectionError("broker down (test)")
        if not self.drop:
            self.sent.append((dict(payload), message_id))

    def at(self, **kw) -> datetime:
        return T0 + timedelta(**kw)

    def set(self, when: datetime) -> None:
        self.clock.at = when

    def advance(self, **kw) -> None:
        self.clock.advance(**kw)

    # --- one tick of each component --------------------------------------------------------------
    def sweep(self):
        return sweep.sweep_once(self.factory)

    def relay(self, owner: str = "relay:test"):
        return relay.relay_once(self.factory, self.sender, owner)

    def watchdog(self):
        return watchdog.recover_once(self.factory)

    def deliver(self, worker_name: str = "worker:test") -> list[str]:
        batch, self.sent = self.sent, []
        out = [worker.handle(self.factory, p, worker_name) for p, _ in batch]
        self.outcomes += out
        return out

    def pump(self, rounds: int = 1) -> list[str]:
        out: list[str] = []
        for _ in range(rounds):
            self.sweep()
            self.relay()
            out += self.deliver()
        return out


def enable(monkeypatch, at: datetime = T0) -> Rig:
    """Dispatch ON (simulated provider must already be on, via the ``sim`` fixture) + a shared clock."""
    s = get_settings()
    monkeypatch.setattr(s, "dispatch_enabled", True)
    monkeypatch.setattr(s, "dispatch_broker_url", SecretStr("redis://:test-only@127.0.0.1:1/0"))
    monkeypatch.setattr(s, "dispatch_backoff_base_seconds", 2)
    c = sf.freeze(monkeypatch, at)
    monkeypatch.setattr(dclock, "db_time", lambda db: c.at)
    assert s.dispatch_config_problem() is None
    return Rig(clock=c)


# --- building real scheduled posts through the API -------------------------------------------------
@dataclass
class Dest:
    s: object            # factories.Session
    cid: str
    dest: dict
    asset: str


def destination(world, session_for, sim, *, who="alice", client="a", username="acme_roastery_sim",
                person="avery") -> Dest:
    """Explicitly connect a simulated account and upload one verified image (real upload pipeline)."""
    s, cid, dest = sf.connect(world, session_for, sim, who=who, client=client, username=username, person=person)
    asset = next(iter(sf.images(s, cid, [f"p{uuid.uuid4().hex[:6]}.jpg"]).values()))
    return Dest(s, cid, dest, asset)


def schedule_at(d: Dest, due: datetime, *, caption: str = "post", op: str = "schedule") -> dict:
    draft = sf.image_draft(d.s, d.cid, d.asset, caption=caption)
    r = sf.schedule(d.s, d.cid, draft, d.dest, sf.when(due.strftime("%Y-%m-%d"), due.strftime("%H:%M"), "UTC"), op=op)
    assert r.status_code == 200, r.text
    return r.json()


def scheduled_posts(world, session_for, sim, n: int = 1, *, minute: int = 30, **kw):
    """``n`` image posts due at 12:<minute> UTC on 2026-12-20. Returns (session, client_id, dest, ids)."""
    d = destination(world, session_for, sim, **kw)
    ids = [schedule_at(d, T0 + timedelta(minutes=minute), caption=f"post {i}")["id"] for i in range(n)]
    return d.s, d.cid, d.dest, ids


def get(d: Dest, pid) -> dict:
    r = d.s.client.get(f"/api/clients/{d.cid}/drafts/{pid}")
    assert r.status_code == 200, r.text
    return r.json()


def edit(d: Dest, pid, caption: str):
    cur = get(d, pid)
    return d.s.client.patch(f"/api/clients/{d.cid}/drafts/{pid}", headers=d.s.h(),
                            json={"caption": caption, "expected_revision": cur["revision"]})


def transition(d: Dest, pid, action: str):
    cur = get(d, pid)
    return d.s.client.post(f"/api/clients/{d.cid}/drafts/{pid}/transitions", headers=d.s.h(uuid.uuid4().hex),
                           json={"action": action, "expected_version": cur["version"]})


def reschedule(d: Dest, pid, due: datetime, dest: dict | None = None):
    cur = get(d, pid)
    return sf.schedule(d.s, d.cid, cur, dest or d.dest,
                       sf.when(due.strftime("%Y-%m-%d"), due.strftime("%H:%M"), "UTC"), op="reschedule")


def post(db, post_id) -> ScheduledPost:
    db.expire_all()
    return db.execute(select(ScheduledPost).where(ScheduledPost.id == uuid.UUID(str(post_id)))).scalar_one()


def actions(db, post_id) -> list[DispatchAction]:
    db.expire_all()
    return list(db.execute(select(DispatchAction).where(DispatchAction.post_id == uuid.UUID(str(post_id)))
                           .order_by(DispatchAction.created_at)).scalars())


def executions(db, post_id=None) -> list[DispatchExecution]:
    db.expire_all()
    q = select(DispatchExecution).order_by(DispatchExecution.observed_at)
    if post_id is not None:
        q = q.where(DispatchExecution.post_id == uuid.UUID(str(post_id)))
    return list(db.execute(q).scalars())


def outbox(db) -> list[DispatchOutbox]:
    db.expire_all()
    return list(db.execute(select(DispatchOutbox).order_by(DispatchOutbox.id)).scalars())


def events(db, post_id) -> list[str]:
    return list(db.execute(text("SELECT event_type FROM publish_audit_logs WHERE post_id = :p ORDER BY id"),
                           {"p": str(post_id)}).scalars())


def quarantine_fixture(db, post_id, status: str, action_id) -> None:
    """Prompt 6 (T5-15 kept): put a post into an uncertain provider state the way 0006 allows it: a
    FINISHED container and a committed intent (the barrier requires one), then the barrier and status."""
    from flipos_instagram.models import PublishContainer, PublishIntent

    p = post(db, post_id)
    cont = PublishContainer(client_id=p.client_id, post_id=p.id, revision_no=p.current_revision_no,
                            schedule_generation=p.generation, ordinal=0, build=1, wire_kind="IMAGE",
                            provider_environment=p.target_environment, provider_account_id=p.target_account_id,
                            connection_id=p.target_connection_id, connection_generation=p.target_connection_generation,
                            provider_container_id="sim:17900000009999", status="FINISHED")
    db.add(cont)
    db.flush()
    now = db.execute(text("SELECT clock_timestamp()")).scalar_one()
    db.add(PublishIntent(client_id=p.client_id, post_id=p.id, revision_no=p.current_revision_no,
                         schedule_generation=p.generation, provider_environment=p.target_environment,
                         provider_account_id=p.target_account_id, connection_id=p.target_connection_id,
                         connection_generation=p.target_connection_generation, container_id=cont.id,
                         provider_container_id=cont.provider_container_id, action_id=action_id, fence=1,
                         permit=uuid.uuid4(), sender="worker:fixture", status="COMMITTED", committed_at=now))
    db.flush()
    db.execute(text("UPDATE scheduled_posts SET status = :s, publish_barrier_at = :t, "
                    "provider_container_id = 'fixture-container' WHERE id = :p"),
               {"s": status, "t": now, "p": p.id})
    db.commit()
