"""Prompt 6 in-process publishing harness (real PostgreSQL, the real API, the real upload pipeline, the real
dispatcher code path sweep -> outbox -> relay -> worker.handle, and the real LOCAL simulator app).

No sockets: the publish client talks to the simulator app through its ASGI transport, the simulator fetches
media from the API app through an ASGI client addressed to the trusted internal origin, and the worker's own
delivery pre-flight does the same. Everything that crosses those boundaries is the same HTTP the Compose
services exchange (scripts/e2e-publish.sh and test_publish_live.py run that over real sockets).
Test support only; never imported by production code.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from flipos_instagram.dispatch import publisher
from flipos_instagram.main import app as api_app
from flipos_instagram.models import (
    DispatchAction,
    PublishContainer,
    PublishEvidence,
    PublishIntent,
    PublishQuotaReservation,
)
from flipos_instagram.providers import publishing as pub
from flipos_instagram.settings import get_settings
from tests.support import dispatchflow as dfw
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf
from tests.support import schedflow as sf


class Died(BaseException):
    """Raised at a hook point to stop the worker mid-handler with no cleanup (like ``os._exit``)."""


INTERNAL = "http://api-internal:8000"
SIM_ORIGIN = "http://meta-sim:8020"
DUE = dfw.T0 + timedelta(minutes=30)


@dataclass
class Pub:
    rig: dfw.Rig
    sim: object                      # tests.support.simflow.Harness (same simulator app as the connect flow)
    trace: list = field(default_factory=list)

    # --- simulator ledger (independent of the application database) ------------------------------
    def ledger(self) -> dict:
        r = self.sim.http.get("/sim/admin/publish/ledger")
        assert r.status_code == 200, r.text
        return r.json()

    def counts(self) -> dict:
        c = self.ledger()["counters"]
        return {"publish_requests": c["requests"]["publish"], "accepted": c["publish_writes_accepted"],
                "committed": c["publications_committed"], "create_requests": c["requests"]["create"],
                "containers": c["containers_created"], "status_reads": c["requests"]["status"],
                "quota_reads": c["requests"]["quota"], "fetches": c["media_fetches"],
                "fetch_failures": c["media_fetch_failures"]}

    def faults(self, *rules: dict) -> None:
        r = self.sim.http.post("/sim/admin/publish/faults", json={"rules": list(rules)})
        assert r.status_code == 200, r.text

    def quota(self, account: str, **kw) -> None:
        r = self.sim.http.post("/sim/admin/publish/quota", json={"account": account.removeprefix("sim:"), **kw})
        assert r.status_code == 200, r.text

    def log(self, op: str) -> list[dict]:
        return [e for e in self.ledger()["log"] if e["op"] == op]

    # --- driving the dispatcher ------------------------------------------------------------------
    def deliver(self, worker_name: str = "worker:test") -> list[str]:
        from flipos_instagram.dispatch import worker
        batch, self.rig.sent = self.rig.sent, []
        out = []
        for p, _ in batch:
            try:
                out.append(worker.handle(self.rig.factory, p, worker_name))
            except Died as e:
                out.append(f"died:{e}")
        self.trace += out
        return out

    def tick(self, rounds: int = 1) -> list[str]:
        out: list[str] = []
        for _ in range(rounds):
            self.rig.sweep()
            self.rig.relay()
            out += self.deliver()
        return out

    def ready(self, db, pid, *, rounds: int = 15, sleep: float = 0.0) -> None:
        """Pump (time standing still, before due) until every container of the post is FINISHED."""
        import time
        for _ in range(rounds):
            p = dfw.post(db, pid)
            if p.publish_stage == "ready_waiting_for_due" and p.status == "PREPARED":
                return
            if p.status not in ("PENDING", "QUEUED", "PREPARING", "PREPARED"):
                raise AssertionError(f"left preparation: {p.status} {p.publish_reason} {self.trace[-6:]}")
            self.tick()
            self.rig.advance(seconds=6)       # past the poll interval, still before due
            if sleep:
                time.sleep(sleep)
        raise AssertionError(f"not ready: {dfw.post(db, pid).publish_stage} {self.trace[-8:]}")

    def until(self, db, pid, statuses: set[str], *, rounds: int = 40, step: timedelta | None = None) -> str:
        """Pump (advancing the shared clock by ``step`` per round) until the post reaches a status."""
        for _ in range(rounds):
            st = dfw.post(db, pid).status
            if st in statuses:
                return st
            self.tick()
            db.expire_all()
            if step:
                self.rig.advance(seconds=step.total_seconds())
        st = dfw.post(db, pid).status
        assert st in statuses, f"post stuck in {st} ({dfw.post(db, pid).publish_stage}); trace tail {self.trace[-8:]}"
        return st


def payload(a: DispatchAction, seq: int | None = None) -> dict:
    """A broker message exactly as the relay builds it (ids only), e.g. to redeliver an old one."""
    return {"v": 1, "action_id": str(a.id), "client_id": str(a.client_id), "seq": seq or a.delivery_seq,
            "message_id": str(uuid.uuid4())}


def die_at(monkeypatch, point: str, *, times: int = 1, then=None) -> None:
    """Make the worker 'die' (or run ``then`` instead) the next ``times`` it reaches a hook point."""
    from flipos_instagram.dispatch import faults
    real, left = faults.hit, {"n": times}

    def hit(p, **ctx):
        if p == point and left["n"] > 0:
            left["n"] -= 1
            if then is None:
                raise Died(p)
            then()
            return None
        return real(p, **ctx)
    monkeypatch.setattr(faults, "hit", hit)


def to_due(ps: Pub, db, pid, *, due: datetime = DUE, sleep: float = 0.0) -> None:
    """Prepare (inside every format's lead), build containers until ready, then stand at the due instant."""
    ps.rig.set(due - timedelta(seconds=100))
    ps.ready(db, pid, sleep=sleep)
    ps.rig.set(due)
    # the first round at the due instant performs the HANDOFF only; the next tick is the publish attempt
    for _ in range(2):
        if dfw.post(db, pid).status == "AWAITING_PUBLISHER":
            return
        ps.tick()
    assert dfw.post(db, pid).status == "AWAITING_PUBLISHER", (dfw.post(db, pid).status, ps.trace[-4:])


def enable(monkeypatch, sim, *, at: datetime = dfw.T0, early: bool = True, **settings) -> Pub:
    """Dispatch + simulated publishing ON, wired to the in-process simulator and API."""
    rig = dfw.enable(monkeypatch, at)
    s = get_settings()
    for k, v in {"publish_simulation_enabled": True, "media_internal_base_url": INTERNAL,
                 "sim_internal_url": SIM_ORIGIN, "publish_early_provider_prepare": early,
                 "publish_poll_interval_seconds": 5, "publish_reconcile_interval_seconds": 30,
                 "publish_quota_defer_seconds": 30, **settings}.items():
        monkeypatch.setattr(s, k, v)
    monkeypatch.setenv("SIM_MEDIA_ORIGIN", INTERNAL)
    monkeypatch.setenv("SIM_IMAGE_PROCESSING_SECONDS", "0")
    monkeypatch.setenv("SIM_VIDEO_PROCESSING_SECONDS", "0")
    assert s.publish_config_problem() is None, s.publish_config_problem()
    sim.state.http_factory = lambda: TestClient(api_app, base_url=INTERNAL)
    publisher.set_delivery_http(lambda: TestClient(api_app, base_url=INTERNAL))
    pub.set_client_override(pub.simulated_client(SIM_ORIGIN, s, transport=sim.http._transport))
    return Pub(rig=rig, sim=sim)


def disable() -> None:
    pub.set_client_override(None)
    publisher.set_delivery_http(None)


# --- content ------------------------------------------------------------------------------------------
def video_asset(d: dfw.Dest, purpose: str = "REEL", seconds: float = 3.5) -> str:
    r = mf.upload(d.s, d.cid, fx.video(540, 960, seconds), "video/mp4", purpose, filename=f"v{uuid.uuid4().hex[:6]}.mp4")
    assert r["status"] == "READY", r
    return r["asset"]["id"]


def image_asset(d: dfw.Dest, purpose: str = "FEED_IMAGE", seed: int = 0) -> str:
    r = mf.upload(d.s, d.cid, fx.jpeg(1080, 1080, color=(30 + seed * 17 % 200, 90, 60)), "image/jpeg", purpose,
                  filename=f"i{uuid.uuid4().hex[:6]}.jpg")
    assert r["status"] == "READY", r
    return r["asset"]["id"]


def schedule(d: dfw.Dest, fmt: str, media: list[str], *, due: datetime = DUE, caption: str = "simulated post") -> dict:
    r = mf.create_draft(d.s, d.cid, caption=caption, fmt=fmt, media=media)
    assert r.status_code == 201, r.text
    w = sf.when(due.strftime("%Y-%m-%d"), due.strftime("%H:%M"), "UTC")
    r = sf.schedule(d.s, d.cid, r.json(), d.dest, w)
    assert r.status_code == 200, r.text
    return r.json()


# --- database views -----------------------------------------------------------------------------------
def containers(db, pid) -> list[PublishContainer]:
    db.expire_all()
    return list(db.execute(select(PublishContainer).where(PublishContainer.post_id == uuid.UUID(str(pid)))
                           .order_by(PublishContainer.ordinal, PublishContainer.build)).scalars())


def intent(db, pid) -> PublishIntent | None:
    db.expire_all()
    return db.execute(select(PublishIntent).where(PublishIntent.post_id == uuid.UUID(str(pid)))).scalar_one_or_none()


def evidence(db, pid) -> list[PublishEvidence]:
    db.expire_all()
    return list(db.execute(select(PublishEvidence).where(PublishEvidence.post_id == uuid.UUID(str(pid)))
                           .order_by(PublishEvidence.id)).scalars())


def reservations(db) -> list[PublishQuotaReservation]:
    db.expire_all()
    return list(db.execute(select(PublishQuotaReservation).order_by(PublishQuotaReservation.reserved_at)).scalars())


def provider_actions(db, pid, step: str | None = None) -> list[DispatchAction]:
    return [a for a in dfw.actions(db, pid) if a.step != "PREPARE" and a.step != "HANDOFF"
            and (step is None or a.step == step)]
