"""Prompt 5: durable dispatch, in-process against real PostgreSQL (T5-01..09, 13..17, 20).

Real database, real row/advisory locks and real constraints. The broker is a list, so every delivery,
loss and duplicate is explicit, and one controllable instant drives both clocks. Real Redis, real Celery
worker processes, real kills and real database time are in test_dispatch_live.py.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from flipos_instagram.dispatch import core, health, loop, pause, sweep, worker
from flipos_instagram.dispatch import relay as relay_mod
from flipos_instagram.logredact import redact
from flipos_instagram.models import (
    DispatchAction,
    DispatchControlEvent,
    DispatchDelivery,
    DispatchExecution,
    DispatchHeartbeat,
    DispatchOutbox,
    DispatchPause,
    InstagramConnection,
    ScheduledPost,
)
from flipos_instagram.settings import get_settings
from tests.support import dispatchflow as dfw
from tests.support.dispatchflow import T0

M = timedelta(minutes=1)


def _due(minutes: float):
    return T0 + timedelta(minutes=minutes)


# ---------------------------------------------------------------------------------------------- happy
def test_happy_path_prepares_early_and_hands_off_only_at_due_time(world, session_for, sim, monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    _s, _cid, _dest, (pid,) = dfw.scheduled_posts(world, session_for, sim, 1, minute=30)  # due 12:30
    assert rig.pump() == []                                  # 12:00: image lead is 120 s -> 12:28
    assert dfw.post(db, pid).status == "PENDING"
    rig.set(_due(28))
    assert rig.pump() == ["completed"]
    p = dfw.post(db, pid)
    assert p.status == "PREPARED" and p.next_action == "HANDOFF" and p.prepared_at == _due(28)
    rig.set(_due(30) - timedelta(seconds=1))
    assert rig.pump() == []
    assert dfw.post(db, pid).status == "PREPARED"
    rig.set(_due(30))
    assert rig.pump() == ["completed"]
    p = dfw.post(db, pid)
    assert p.status == "AWAITING_PUBLISHER" and p.handed_off_at == _due(30)
    assert p.provider_container_id is None and p.provider_media_id is None and p.published_at is None
    ex = dfw.executions(db, pid)
    assert [e.step for e in ex] == ["PREPARE", "HANDOFF"] and all(e.mode == "simulated" for e in ex)
    assert "dispatch.handed_off_simulated" in dfw.events(db, pid)
    view = dfw.get(dfw.Dest(_s, _cid, _dest, ""), pid)["dispatch"]
    assert view["state"] == "awaiting_publisher" and view["tone"] != "success" and view["simulated"] is True
    assert "not published" in view["label"] and view["handed_off_at"] and view["prepared_at"]


# --------------------------------------------------------------------------------- T5-01 sweeper races
def test_t5_01_parallel_sweeps_and_relays_create_one_action_and_one_send_per_post(world, session_for, sim,
                                                                                    monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    monkeypatch.setattr(get_settings(), "dispatch_sweep_per_client", 50)
    d = dfw.destination(world, session_for, sim)
    ids = [dfw.schedule_at(d, _due(30), caption=f"race {i}")["id"] for i in range(24)]
    rig.set(_due(29))
    barrier, errors = threading.Barrier(4), []

    def run():
        try:
            barrier.wait()
            for _ in range(3):
                sweep.sweep_once(rig.factory)
        except Exception as e:  # pragma: no cover - reported below
            errors.append(repr(e))

    threads = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert errors == []
    n = db.execute(select(func.count()).select_from(DispatchAction)).scalar_one()
    assert n == 24
    assert db.execute(select(func.count()).select_from(DispatchOutbox)).scalar_one() == 24
    assert {dfw.post(db, i).status for i in ids} == {"QUEUED"}
    # two relays at once: every row is leased by exactly one of them
    monkeypatch.setattr(get_settings(), "dispatch_inflight_per_client", 100)
    sent_a, sent_b = [], []
    barrier2 = threading.Barrier(2)

    def relay_into(out):
        barrier2.wait()
        relay_mod.relay_once(rig.factory, lambda p, m: out.append(m), f"relay:{len(out)}:{id(out)}")

    ts = [threading.Thread(target=relay_into, args=(x,)) for x in (sent_a, sent_b)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert len(sent_a) + len(sent_b) == 24 and not set(sent_a) & set(sent_b)
    rig.sent = []
    for m in sent_a + sent_b:
        row = db.execute(select(DispatchOutbox).where(DispatchOutbox.message_id == uuid.UUID(m))).scalar_one()
        rig.sent.append(({"v": 1, "action_id": str(row.action_id), "client_id": str(row.client_id),
                          "seq": row.delivery_seq, "message_id": m}, m))
    assert set(rig.deliver()) == {"completed"}
    assert len(dfw.executions(db)) == 24


# ------------------------------------------------------------------------------ T5-02 crash before enqueue
def test_t5_02_crash_inside_sweep_commits_nothing_and_crash_after_commit_loses_nothing(world, session_for, sim,
                                                                                       monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    _s, _c, _d, (pid,) = dfw.scheduled_posts(world, session_for, sim, 1, minute=30)
    rig.set(_due(29))
    real_arm = core.arm

    def boom(*a, **k):
        raise RuntimeError("process died before commit (test)")

    monkeypatch.setattr(core, "arm", boom)
    with pytest.raises(RuntimeError):
        rig.sweep()
    assert dfw.actions(db, pid) == [] and dfw.outbox(db) == [] and dfw.post(db, pid).status == "PENDING"
    monkeypatch.setattr(core, "arm", real_arm)
    rig.sweep()                                   # commits action + outbox + QUEUED in one transaction ...
    assert dfw.post(db, pid).status == "QUEUED" and [o.status for o in dfw.outbox(db)] == ["PENDING"]
    # ... and then the process dies before Redis is ever contacted: the outbox row is durable,
    # a later relay process sends it
    assert rig.sent == []
    rig.relay(owner="relay:restarted")
    assert rig.deliver() == ["completed"]
    assert dfw.post(db, pid).status == "PREPARED"


# -------------------------------------------------------------------- T5-03 relay crash and lost message
def test_t5_03_relay_crash_before_and_after_send_and_lost_message(world, session_for, sim, monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    ids = [dfw.schedule_at(d, _due(30), caption=x)["id"] for x in "abc"]
    rig.set(_due(29))
    rig.sweep()
    action_of = {str(dfw.actions(db, p)[0].id): p for p in ids}
    # (1) relay leases everything and dies BEFORE sending: leases expire, the watchdog returns the rows
    with rig.factory() as s:
        leased = relay_mod.lease_batch(s, "relay:dead", relay_mod.RelayResult())
        s.commit()
    assert len(leased) == 3 and {o.status for o in dfw.outbox(db)} == {"LEASED"}
    rig.advance(seconds=get_settings().dispatch_relay_lease_seconds + 1)
    assert rig.watchdog().relay_leases_released == 3
    # (2) the next relay sends one message, then dies AFTER sending but BEFORE recording SENT
    calls = []

    def send_then_die(payload, mid):
        calls.append(payload)
        rig.sent.append((payload, mid))
        raise SystemExit("relay killed after send (test)")

    with pytest.raises(SystemExit):
        relay_mod.relay_once(rig.factory, send_then_die, "relay:2")
    first = action_of[calls[0]["action_id"]]
    assert rig.deliver() == ["completed"]             # the message did arrive and ran
    rig.advance(seconds=get_settings().dispatch_relay_lease_seconds + 1)
    rig.watchdog()
    # (3) the leftover announcement for the finished action is abandoned, not re-sent; of the other two,
    # the broker accepts both and loses one
    rig.relay()
    assert {o.status for o in dfw.outbox(db) if action_of[str(o.action_id)] == first} == {"ABANDONED"}
    assert sorted(action_of[p["action_id"]] for p, _ in rig.sent) == sorted(x for x in ids if x != first)
    lost = [rig.sent[0]]
    victim = action_of[lost[0][0]["action_id"]]
    rig.sent = rig.sent[1:]
    assert rig.deliver() == ["completed"]
    assert dfw.post(db, victim).status == "QUEUED"
    rig.advance(seconds=get_settings().dispatch_delivery_deadline_seconds + 1)
    assert rig.watchdog().lost_rearmed == 1
    act = dfw.actions(db, victim)[0]
    assert act.delivery_seq == 2 and act.last_error_code == "message_lost"
    rig.advance(seconds=get_settings().dispatch_backoff_max_seconds + 1)
    rig.relay()
    rig.sent = lost + rig.sent                    # the "lost" message turns up late, before the new one
    assert rig.deliver() == ["ignored", "completed"]
    assert "stale_sequence" in {x.outcome for x in db.execute(select(DispatchDelivery)).scalars()}
    for pid in ids:
        assert dfw.post(db, pid).status == "PREPARED"
        assert len(dfw.executions(db, pid)) == 1


# ------------------------------------------------------------------------------------- T5-04 fencing
def test_t5_04_expired_claim_is_fenced_out_and_cannot_overwrite_the_newer_attempt(world, session_for, sim,
                                                                                    monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    _s, _c, _d, (pid,) = dfw.scheduled_posts(world, session_for, sim, 1, minute=30)
    rig.set(_due(29))
    rig.sweep()
    rig.relay()
    ((payload, _),) = rig.sent
    rig.sent = []
    with rig.factory() as s:
        old = worker.claim(s, payload, "worker:A")       # worker A claims, then stalls (GC pause, SIGSTOP...)
    assert old is not None and old.fence == 1 and dfw.post(db, pid).status == "PREPARING"
    rig.advance(seconds=get_settings().dispatch_lease_seconds + 1)
    assert rig.watchdog().claims_recovered == 1
    assert dfw.post(db, pid).status == "QUEUED"
    rig.advance(seconds=get_settings().dispatch_backoff_max_seconds + 1)
    rig.relay()
    assert rig.deliver("worker:B") == ["completed"]       # B: fence 2
    act = dfw.actions(db, pid)[0]
    assert act.fence == 2 and act.status == "SUCCEEDED"
    # A wakes up: every write it attempts is refused by the fence
    assert worker.heartbeat(rig.factory, old, "worker:A") is False
    assert worker.complete(rig.factory, old, "worker:A", {"simulated": True}) == "fenced_out"
    assert worker.fail(rig.factory, old, "late", permanent=True) == "fenced_out"
    assert dfw.post(db, pid).status == "PREPARED" and len(dfw.executions(db, pid)) == 1
    # and the completion record itself is unique per logical step
    e = dfw.executions(db, pid)[0]
    with pytest.raises(IntegrityError), rig.factory() as s:
        s.add(DispatchExecution(client_id=e.client_id, post_id=e.post_id, revision_no=e.revision_no,
                                schedule_generation=e.schedule_generation, step="PREPARE", action_id=e.action_id,
                                fence=99, mode="simulated", observed_at=e.observed_at, details={}))
        s.commit()


# ---------------------------------------------------------------------- T5-05 cancel / reschedule / edit
def test_t5_05_cancel_reschedule_edit_and_unschedule_while_queued_preparing_or_prepared(world, session_for, sim,
                                                                                       monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    # Phase 4 still refuses edits within SCHEDULE_MIN_LEAD (5 min) of the due time, so give the image
    # format a 30-minute preparation lead: the posts are held by the dispatcher well before that.
    monkeypatch.setattr(get_settings(), "dispatch_prepare_lead_image", 1800)
    d = dfw.destination(world, session_for, sim)
    cancel_q, resched_p, edit_ing, unsched_q = (dfw.schedule_at(d, _due(30), caption=x)["id"]
                                                for x in ("cancel", "resched", "edit", "unsched"))
    rig.set(_due(1))
    rig.sweep()
    rig.relay()
    inflight = {p["action_id"]: (p, m) for p, m in rig.sent}
    rig.sent = []
    aid = {pid: str(dfw.actions(db, pid)[0].id) for pid in (cancel_q, resched_p, edit_ing, unsched_q)}
    # resched_p gets prepared first; edit_ing is mid-preparation (claimed by a worker that is still working)
    assert worker.handle(rig.factory, inflight[aid[resched_p]][0], "w") == "completed"
    with rig.factory() as s:
        mid = worker.claim(s, inflight[aid[edit_ing]][0], "worker:slow")
    assert dfw.post(db, resched_p).status == "PREPARED" and dfw.post(db, edit_ing).status == "PREPARING"

    assert dfw.transition(d, cancel_q, "cancel").status_code == 200
    assert dfw.transition(d, unsched_q, "unschedule").status_code == 200
    r = dfw.edit(d, edit_ing, "edited while preparing")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "PENDING" and r.json()["dispatch"]["state"] == "pending"
    r = dfw.reschedule(d, resched_p, _due(45))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "PENDING"
    for pid in (cancel_q, edit_ing, unsched_q):
        assert dfw.actions(db, pid)[0].status == "SUPERSEDED"
    assert {dfw.post(db, cancel_q).status, dfw.post(db, unsched_q).status} == {"CANCELLED", "DRAFT"}

    # the stale messages and the slow worker change nothing
    assert worker.handle(rig.factory, inflight[aid[cancel_q]][0], "w") == "ignored"
    assert worker.handle(rig.factory, inflight[aid[unsched_q]][0], "w") == "ignored"
    assert worker.complete(rig.factory, mid, "worker:slow", {"simulated": True}) == "fenced_out"
    assert dfw.executions(db, edit_ing) == [] and dfw.executions(db, cancel_q) == []
    # the old 12:30 handoff never happens for the rescheduled post (it is prepared again for 12:45)
    rig.set(_due(30))
    rig.pump(2)
    assert dfw.post(db, resched_p).status == "PREPARED" and dfw.post(db, resched_p).handed_off_at is None
    assert dfw.post(db, edit_ing).status == "AWAITING_PUBLISHER"     # new revision prepared and handed off
    ex = dfw.executions(db, edit_ing)
    assert {e.revision_no for e in ex} == {dfw.post(db, edit_ing).current_revision_no}
    rig.set(_due(45))
    rig.pump(2)
    p = dfw.post(db, resched_p)
    assert p.status == "AWAITING_PUBLISHER" and p.handed_off_at == _due(45)
    assert [e.step for e in dfw.executions(db, resched_p) if e.schedule_generation == p.generation] == \
        ["PREPARE", "HANDOFF"]
    assert dfw.post(db, cancel_q).status == "CANCELLED" and dfw.post(db, unsched_q).status == "DRAFT"


# ------------------------------------------------------------------- T5-06 early preparation, fast clock
def test_t5_06_premature_handoff_waits_for_database_due_time(world, session_for, sim, monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    _s, _c, _d, (pid,) = dfw.scheduled_posts(world, session_for, sim, 1, minute=30)
    rig.set(_due(28))
    rig.pump()
    assert dfw.post(db, pid).status == "PREPARED"
    # a buggy or fast-clocked sweeper queues the HANDOFF two minutes early
    with rig.factory() as s:
        p = s.execute(select(ScheduledPost).where(ScheduledPost.id == uuid.UUID(pid)).with_for_update()).scalar_one()
        sweep._new_action(s, p, "HANDOFF", eligible_at=p.scheduled_at, now=_due(28))
        s.commit()
    rig.relay()
    assert rig.deliver() == ["ignored"]
    act = next(a for a in dfw.actions(db, pid) if a.step == "HANDOFF")
    assert act.status == "RETRY_WAIT" and act.last_error_code == "not_due" and act.next_attempt_at == _due(30)
    assert dfw.post(db, pid).status == "PREPARED" and dfw.post(db, pid).handed_off_at is None
    rig.set(_due(30) - timedelta(microseconds=1))
    rig.pump()
    assert dfw.post(db, pid).status == "PREPARED"
    rig.set(_due(30))
    rig.pump(2)
    assert dfw.post(db, pid).status == "AWAITING_PUBLISHER" and dfw.post(db, pid).handed_off_at == _due(30)
    assert len([e for e in dfw.executions(db, pid) if e.step == "HANDOFF"]) == 1


def test_t5_06_dispatch_code_never_reads_a_local_clock_for_a_gate():
    """A fast local clock cannot open a gate: no dispatch module CALLS a wall-clock function of the
    process (monotonic durations are fine); every instant comes from PostgreSQL's clock_timestamp()."""
    import ast

    root = Path(__file__).resolve().parents[2] / "src" / "flipos_instagram" / "dispatch"
    forbidden = {("datetime", "now"), ("datetime", "utcnow"), ("datetime", "today"), ("date", "today"),
                 ("time", "time"), ("time", "time_ns"), ("time", "localtime"), ("time", "gmtime"),
                 ("func", "now"), ("func", "current_timestamp")}
    bad = []
    for f in sorted(root.glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) and (node.func.value.id, node.func.attr) in forbidden:
                bad.append(f"{f.name}:{node.lineno} {node.func.value.id}.{node.func.attr}()")
    # updated_at bookkeeping may use the transaction time; it never decides anything
    bad = [b for b in bad if not b.endswith("func.now()") or not _only_updated_at(root, b)]
    assert bad == []
    assert "clock_timestamp()" in (root / "clock.py").read_text(encoding="utf-8")


def _only_updated_at(root, finding: str) -> bool:
    name, rest = finding.split(":", 1)
    line = (root / name).read_text(encoding="utf-8").splitlines()[int(rest.split()[0]) - 1]
    return "updated_at=func.now()" in line


# --------------------------------------------------------------- T5-07 40-minute outage, grace, deadline
@pytest.mark.parametrize(("at", "expected"), [
    (timedelta(0), "AWAITING_PUBLISHER"),                    # exactly due + 10 min: still allowed
    (timedelta(microseconds=1), "MISSED"),                   # one microsecond later: missed
])
def test_t5_07_outage_marks_missed_and_the_exact_deadline_is_inclusive(world, session_for, sim, monkeypatch, db,
                                                                       at, expected):
    rig = dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    early = dfw.schedule_at(d, _due(15), caption="early")["id"]
    edge = dfw.schedule_at(d, _due(20), caption="edge")["id"]
    later = dfw.schedule_at(d, _due(60), caption="later")["id"]
    rig.set(_due(13))
    rig.pump()
    assert dfw.post(db, early).status == "PREPARED"
    # the whole dispatcher is down from 12:13 to 12:30 + ``at`` (a 17-minute outage, worse with 40 below)
    rig.set(_due(30) + at)
    rig.pump(3)
    assert dfw.post(db, early).status == "MISSED" and dfw.post(db, early).dispatch_reason == "missed_deadline"
    assert dfw.post(db, early).missed_at == _due(30) + at
    assert dfw.post(db, edge).status == expected
    if expected == "AWAITING_PUBLISHER":
        assert dfw.post(db, edge).handed_off_at == _due(30)
    else:
        assert dfw.executions(db, edge) == []
    assert dfw.post(db, later).status == "PENDING"
    assert all(a.status in ("SUPERSEDED", "SUCCEEDED") for a in dfw.actions(db, early))


def test_t5_07_forty_minute_outage_never_releases_late_work(world, session_for, sim, monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    ids = [dfw.schedule_at(d, _due(10 + 5 * i), caption=f"o{i}")["id"] for i in range(8)]   # 12:10 .. 12:45
    rig.set(_due(9))
    rig.pump()                              # 12:10 prepared; the rest wait for their windows
    rig.set(_due(9) + timedelta(minutes=40))  # dispatcher back at 12:49 after 40 minutes
    rig.pump(3)
    st = {dfw.post(db, i).scheduled_at: dfw.post(db, i).status for i in ids}
    for due, status in st.items():
        if due + timedelta(minutes=10) < _due(49):
            assert status == "MISSED", (due, status)
        else:
            assert status == "AWAITING_PUBLISHER", (due, status)     # still inside grace: handed off late
    assert all(dfw.post(db, i).handed_off_at is None for i in ids if dfw.post(db, i).status == "MISSED")
    # MISSED is final for dispatch: nothing resends it automatically, however long we keep sweeping
    rig.set(_due(300))
    rig.pump(2)
    rig.watchdog()
    assert {dfw.post(db, i).status for i in ids} <= {"MISSED", "AWAITING_PUBLISHER"}


# ---------------------------------------------------------------------------------- T5-08 fairness
def test_t5_08_a_busy_client_cannot_starve_a_small_one(world, session_for, sim, monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    s = get_settings()
    monkeypatch.setattr(s, "dispatch_sweep_batch", 8)
    monkeypatch.setattr(s, "dispatch_sweep_per_client", 5)
    monkeypatch.setattr(s, "dispatch_inflight_per_client", 3)
    big = dfw.destination(world, session_for, sim, who="alice", client="a")
    small = dfw.destination(world, session_for, sim, who="carol", client="b", username="acme_newhandle_sim",
                            person="morgan")
    db.execute(update(type(world.clients["b"])).where(type(world.clients["b"]).id == world.clients["b"].id)
               .values(requires_approval=False))
    db.commit()
    big_ids = [dfw.schedule_at(big, _due(30), caption=f"big {i}")["id"] for i in range(30)]
    small_ids = [dfw.schedule_at(small, _due(30), caption=f"small {i}")["id"] for i in range(2)]
    rig.set(_due(29))
    rig.sweep()
    assert {dfw.post(db, i).status for i in small_ids} == {"QUEUED"}          # in the very first batch
    assert sum(dfw.post(db, i).status == "QUEUED" for i in big_ids) == 5
    rig.relay()
    sent_clients = [p["client_id"] for p, _ in rig.sent]
    assert sent_clients.count(str(world.clients["a"].id)) == 3 and sent_clients.count(str(world.clients["b"].id)) == 2
    rig.deliver()
    assert {dfw.post(db, i).status for i in small_ids} == {"PREPARED"}
    for _ in range(20):
        rig.pump()
    assert {dfw.post(db, i).status for i in big_ids} == {"PREPARED"}


# ------------------------------------------------------------------------------- T5-09 disabled modes
class _NoWait(threading.Event):
    def wait(self, timeout=None):
        return False


@pytest.mark.parametrize(("patch", "reason"), [
    ({"dispatch_enabled": False}, "dispatch_disabled"),
    ({"instagram_provider_mode": "disabled"}, "provider_disabled"),
    ({"environment": "production"}, "simulation_refused_in_production"),
    ({"dispatch_broker_url": None}, "broker_not_configured"),
])
def test_t5_09_every_process_idles_with_a_reason_and_changes_nothing(world, session_for, sim, monkeypatch, db,
                                                                     patch, reason):
    rig = dfw.enable(monkeypatch)
    _s, _c, _d, (pid,) = dfw.scheduled_posts(world, session_for, sim, 1, minute=30)
    rig.set(_due(29))
    rig.sweep()
    rig.relay()
    ((payload, _),) = rig.sent
    for k, v in patch.items():
        monkeypatch.setattr(get_settings(), k, v)
    assert get_settings().dispatch_config_problem() == reason
    for role in ("sweep", "relay", "watchdog"):
        loop.run(role, _NoWait(), max_iterations=1)
    beats = {b.component: b.state for b in db.execute(select(DispatchHeartbeat)).scalars()}
    assert beats == {"sweep": f"idle:{reason}", "relay": f"idle:{reason}", "watchdog": f"idle:{reason}"}
    assert worker.handle(rig.factory, payload, "w") == "ignored"
    out = db.execute(select(DispatchDelivery.outcome).order_by(DispatchDelivery.received_at.desc())).scalars().first()
    assert out == f"idle:{reason}"
    assert dfw.post(db, pid).status == "QUEUED" and dfw.executions(db) == []


def test_t5_09_production_refuses_fault_injection_and_the_defaults_are_off(monkeypatch):
    from flipos_instagram.dispatch import faults
    from flipos_instagram.settings import Settings

    for k in ("DISPATCH_ENABLED", "DISPATCH_BROKER_URL", "DISPATCH_FAULT_INJECTION"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("INSTAGRAM_PROVIDER_MODE", "disabled")
    s = Settings()
    assert s.dispatch_enabled is False and s.dispatch_fault_injection is False
    assert s.dispatch_config_problem() == "dispatch_disabled"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("DISPATCH_FAULT_INJECTION", "true")
    with pytest.raises(ValueError):
        Settings()
    monkeypatch.setattr(get_settings(), "dispatch_fault_injection", True)
    monkeypatch.setattr(get_settings(), "dispatch_fault_file", "/nonexistent")
    monkeypatch.setattr(get_settings(), "environment", "production")
    assert faults.enabled() is False


# ------------------------------------------------------------------------------------- T5-13 pauses
def test_t5_13_pause_controls_block_claims_and_handoffs_and_resume_rechecks(world, session_for, sim, monkeypatch,
                                                                             db):
    rig = dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    a = dfw.schedule_at(d, _due(30), caption="a")["id"]
    b = dfw.schedule_at(d, _due(32), caption="b")["id"]             # prepare window opens 12:30
    late = dfw.schedule_at(d, _due(33), caption="late")["id"]
    rig.set(_due(29))
    rig.sweep()
    rig.relay()                                       # a's message is in flight
    r = d.s.client.post(f"/api/clients/{d.cid}/dispatch/pause", headers=d.s.h(), json={"scope": "client",
                                                                                       "reason": "maintenance"})
    assert r.status_code == 200 and r.json()["changed"] is True
    assert d.s.client.post(f"/api/clients/{d.cid}/dispatch/pause", headers=d.s.h(),
                           json={"scope": "client"}).json()["changed"] is False          # idempotent
    assert rig.deliver() == ["ignored"]                 # claim refused: paused
    act = dfw.actions(db, a)[0]
    assert act.status == "RETRY_WAIT" and act.last_error_code == "paused_client" and act.attempts == 0
    rig.set(_due(30))
    rig.pump(3)
    assert dfw.post(db, b).status == "PENDING" and dfw.post(db, b).dispatch_reason == "paused_client"
    assert dfw.get(d, b)["dispatch"]["state"] == "paused_client"
    st = d.s.client.get(f"/api/clients/{d.cid}/dispatch").json()
    assert [p["scope"] for p in st["pauses"]] == ["CLIENT"] and st["simulation_only"] is True
    # resume at 12:41: a (deadline 12:40) is MISSED; b and late are still within grace and go through
    rig.set(_due(41))
    r = d.s.client.post(f"/api/clients/{d.cid}/dispatch/resume", headers=d.s.h(), json={"scope": "client"})
    assert r.status_code == 200 and r.json()["changed"] is True
    rig.pump(4)
    assert dfw.post(db, a).status == "MISSED"
    assert dfw.post(db, b).status == "AWAITING_PUBLISHER" and dfw.post(db, late).status == "AWAITING_PUBLISHER"
    kinds = [e.event_type for e in db.execute(select(DispatchControlEvent).order_by(DispatchControlEvent.id)).scalars()]
    assert kinds == ["dispatch.pause.client", "dispatch.resume.client"]
    assert {"dispatch.paused", "dispatch.resumed"} <= set(db.execute(text(
        "SELECT event_type FROM publish_audit_logs WHERE post_id IS NULL")).scalars())


def test_t5_13_prepared_post_is_not_handed_off_while_paused_and_account_and_global_scopes(world, session_for, sim,
                                                                                         monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    pid = dfw.schedule_at(d, _due(30))["id"]
    rig.set(_due(29))
    rig.pump()
    assert dfw.post(db, pid).status == "PREPARED"
    account = db.execute(select(InstagramConnection.provider_account_id).where(
        InstagramConnection.id == uuid.UUID(d.dest["connection_id"]))).scalar_one()
    r = d.s.client.post(f"/api/clients/{d.cid}/dispatch/pause", headers=d.s.h(),
                        json={"scope": "account", "account_id": account})
    assert r.status_code == 200, r.text
    rig.set(_due(30))
    rig.pump(2)
    assert dfw.post(db, pid).status == "PREPARED" and dfw.post(db, pid).dispatch_reason == "paused_account"
    assert d.s.client.post(f"/api/clients/{d.cid}/dispatch/resume", headers=d.s.h(),
                           json={"scope": "account", "account_id": account}).json()["changed"] is True
    with rig.factory() as s:                                   # global pause: privileged CLI path only
        pause.pause(s, scope="GLOBAL", reason="ops", actor_user_id=None, via="cli")
        s.commit()
    rig.pump(2)
    assert dfw.post(db, pid).status == "PREPARED" and dfw.post(db, pid).dispatch_reason == "paused_global"
    with rig.factory() as s:
        assert pause.resume(s, scope="GLOBAL", actor_user_id=None, via="cli") == 1
        s.commit()
    rig.set(_due(31))
    rig.pump(2)
    assert dfw.post(db, pid).status == "AWAITING_PUBLISHER"


def test_t5_13_pause_authorization_csrf_and_cross_client(world, session_for, db):
    a = str(world.clients["a"].id)
    b = str(world.clients["b"].id)
    bob = session_for(world.email("bob"), world.password)       # editor of A
    dave = session_for(world.email("dave"), world.password)     # viewer of A
    carol = session_for(world.email("carol"), world.password)   # admin of B only
    alice = session_for(world.email("alice"), world.password)
    body = {"scope": "client"}
    assert bob.client.post(f"/api/clients/{a}/dispatch/pause", headers=bob.h(), json=body).status_code == 403
    assert dave.client.get(f"/api/clients/{a}/dispatch").status_code == 200
    assert dave.client.get(f"/api/clients/{a}/dispatch").json()["can_pause"] is False
    assert dave.client.post(f"/api/clients/{a}/dispatch/pause", headers=dave.h(), json=body).status_code == 403
    assert carol.client.post(f"/api/clients/{a}/dispatch/pause", headers=carol.h(), json=body).status_code == 404
    assert carol.client.get(f"/api/clients/{a}/dispatch").status_code == 404
    r = alice.client.post(f"/api/clients/{a}/dispatch/pause", json=body)                  # no CSRF header
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    r = alice.client.post(f"/api/clients/{a}/dispatch/pause", headers=alice.h(), json={"scope": "global"})
    assert r.status_code == 422                                                           # no GLOBAL over HTTP
    other = world.conns["b"].provider_account_id
    r = alice.client.post(f"/api/clients/{a}/dispatch/pause", headers=alice.h(),
                          json={"scope": "account", "account_id": other})
    assert r.status_code == 404                                   # B's account looks like a missing one
    assert db.execute(select(func.count()).select_from(DispatchPause)).scalar_one() == 0
    assert alice.client.get(f"/api/clients/{b}/dispatch").status_code == 404


def test_t5_13_pause_waits_for_an_in_flight_gated_transaction(world, db):
    """A pause takes the gate exclusively: it cannot commit while a claim/handoff that already passed the
    gate is still inside its transaction, and nothing gated can start after it commits."""
    cid = world.clients["a"].id
    held, release, done = threading.Event(), threading.Event(), {}

    def gated():
        with dfw.get_sessionmaker()() as s:
            core.lock_pause_gate(s, cid)
            held.set()
            release.wait(10)
            s.commit()

    t = threading.Thread(target=gated)
    t.start()
    assert held.wait(10)

    def do_pause():
        with dfw.get_sessionmaker()() as s:
            pause.pause(s, scope="CLIENT", client_id=cid, reason="x", actor_user_id=None, via="cli")
            s.commit()
        done["at"] = time.monotonic()

    p = threading.Thread(target=do_pause)
    p.start()
    time.sleep(0.5)
    assert "at" not in done                      # blocked behind the in-flight gated transaction
    released_at = time.monotonic()
    release.set()
    t.join(10)
    p.join(10)
    assert done["at"] >= released_at


# --------------------------------------------------------------- T5-14 disconnect / edit mid-queue
def test_t5_14_disconnect_mid_queue_blocks_and_reconnect_plus_reschedule_recovers(world, session_for, sim,
                                                                                  monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    pid = dfw.schedule_at(d, _due(30))["id"]
    rig.set(_due(29))
    rig.sweep()
    rig.relay()
    gen = d.dest["connection_generation"]
    r = d.s.client.post(f"/api/clients/{d.cid}/instagram/disconnect", headers=d.s.h(),
                        json={"expected_generation": gen, "confirm": True})
    assert r.status_code == 200, r.text
    assert rig.deliver() == ["ignored"]
    p = dfw.post(db, pid)
    assert p.status == "BLOCKED_AUTH" and p.dispatch_reason == "target_unavailable"
    assert dfw.executions(db, pid) == []
    assert dfw.get(d, pid)["dispatch"]["tone"] == "error"
    # reconnect the SAME account (new generation): the post does not move by itself ...
    d2 = dfw.destination(world, session_for, sim)
    rig.pump(2)
    assert dfw.post(db, pid).status == "BLOCKED_AUTH"
    # ... the operator confirms the new generation by rescheduling (resume_after_reconnect would need the
    # old generation, which no longer exists)
    assert dfw.transition(d, pid, "resume_after_reconnect").status_code == 409
    r = dfw.reschedule(d, pid, _due(40), dest=d2.dest)
    assert r.status_code == 200, r.text
    rig.set(_due(40))
    rig.pump(3)
    assert dfw.post(db, pid).status == "AWAITING_PUBLISHER"


def test_t5_14_edit_while_queued_supersedes_the_queued_message(world, session_for, sim, monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    monkeypatch.setattr(get_settings(), "dispatch_prepare_lead_image", 1800)   # held > 5 min before due
    d = dfw.destination(world, session_for, sim)
    pid = dfw.schedule_at(d, _due(30))["id"]
    rig.set(_due(1))
    rig.sweep()
    rig.relay()
    old_rev = dfw.post(db, pid).current_revision_no
    assert dfw.edit(d, pid, "new caption").status_code == 200
    assert rig.deliver() == ["ignored"]
    rig.set(_due(30))
    rig.pump(3)
    assert dfw.post(db, pid).status == "AWAITING_PUBLISHER"
    ex = dfw.executions(db, pid)
    assert ex and all(e.revision_no == old_rev + 1 for e in ex)


# ---------------------------------------------------------------------------- T5-15 quarantine fixtures
@pytest.mark.parametrize("status", ["PUBLISHING", "UNKNOWN_PUBLISH"])
def test_t5_15_uncertain_publish_states_are_read_only(world, session_for, sim, monkeypatch, db, status):
    rig = dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    pid = dfw.schedule_at(d, _due(30))["id"]
    rig.set(_due(29))
    rig.sweep()
    rig.relay()
    ((payload, _),) = rig.sent
    rig.sent = []
    with rig.factory() as s:
        claim = worker.claim(s, payload, "worker:lost")
    assert claim is not None
    # fixture: an earlier phase left this post in an uncertain provider state with a stale claim
    db.execute(update(ScheduledPost).where(ScheduledPost.id == uuid.UUID(pid))
               .values(status=status, provider_container_id="fixture-container"))
    db.commit()
    snap = lambda: ([(a.status, a.fence, a.delivery_seq, a.lease_expires_at) for a in dfw.actions(db, pid)],  # noqa: E731
                    dfw.post(db, pid).status, dfw.post(db, pid).updated_at)
    before = snap()
    for hours in (1, 30):
        rig.set(_due(29) + timedelta(hours=hours))
        rig.pump(2)
        res = rig.watchdog()
        assert res.reconciliation_required == 1 and res.quarantined[0]["status"] == status
    assert worker.handle(rig.factory, payload, "w") == "ignored"
    assert worker.complete(rig.factory, claim, "worker:lost", {"simulated": True}) == "quarantined"
    assert snap() == before
    assert dfw.executions(db, pid) == []
    assert db.execute(select(DispatchDelivery.outcome).where(DispatchDelivery.outcome == "quarantined")).first()
    assert health.summary(db)["reconciliation_required"] == 1
    assert dfw.get(d, pid)["dispatch"]["label"].startswith("Quarantined")


# ------------------------------------------------------------------------------- T5-16 health races
def test_t5_16_temporary_outage_waits_and_revocation_between_claim_and_complete_blocks(world, session_for, sim,
                                                                                       monkeypatch, db):
    from flipos_instagram.services import connections as conn_svc

    rig = dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    a = dfw.schedule_at(d, _due(30), caption="a")["id"]
    rig.set(_due(29))
    rig.sweep()
    rig.relay()
    sim.state.outage = True
    with rig.factory() as s:
        assert conn_svc.check_health(s, world.clients["a"].id, None, sleep=lambda _: None).status != "ok"
    assert rig.deliver() == ["ignored"]
    act = dfw.actions(db, a)[0]
    assert act.status == "RETRY_WAIT" and act.last_error_code == "target_temporarily_unavailable"
    assert dfw.post(db, a).status == "QUEUED"                      # waiting, not failed, no attempt spent
    sim.state.outage = False
    with rig.factory() as s:
        r = conn_svc.check_health(s, world.clients["a"].id, None)
    assert r.status == "ok" and r.connection.generation == d.dest["connection_generation"]   # no generation bump
    rig.advance(seconds=30)
    rig.pump(2)
    assert dfw.post(db, a).status == "PREPARED"
    # the race: the handoff is claimed, then the account is revoked before the worker completes
    rig.set(_due(30))
    rig.sweep()
    rig.relay()
    ((payload, _),) = rig.sent
    rig.sent = []
    with rig.factory() as s:
        c = worker.claim(s, payload, "worker:race")
    assert c is not None and c.step == "HANDOFF"
    sim.http.post("/sim/admin/revoke-person", params={"person": "avery"})
    with rig.factory() as s:
        assert conn_svc.check_health(s, world.clients["a"].id, None).status == "reconnect_required"
    assert worker.complete(rig.factory, c, "worker:race", {"simulated": True}).startswith("blocked:")
    p = dfw.post(db, a)
    assert p.status == "BLOCKED_AUTH" and p.handed_off_at is None
    assert [e.step for e in dfw.executions(db, a)] == ["PREPARE"]


def test_t5_16_periodic_health_uses_the_phase2_service_and_never_renews(world, session_for, sim, monkeypatch, db):
    from flipos_instagram.dispatch import clock as dclock
    from flipos_instagram.dispatch import connhealth
    from flipos_instagram.services import connections as conn_svc

    dfw.enable(monkeypatch)
    d = dfw.destination(world, session_for, sim)
    monkeypatch.setattr(dclock, "db_time", lambda s: s.execute(text("SELECT clock_timestamp()")).scalar_one()
                        + timedelta(days=1))
    renewals = []
    monkeypatch.setattr(conn_svc, "renew", lambda *a, **k: renewals.append(1))
    out = connhealth.run_once(dfw.get_sessionmaker(), sleep=lambda _: None)
    assert out == {"ok": 1} and renewals == []
    conn = db.execute(select(InstagramConnection).where(
        InstagramConnection.id == uuid.UUID(d.dest["connection_id"]))).scalar_one()
    assert conn.generation == d.dest["connection_generation"] and conn.status == "ACTIVE"
    monkeypatch.setattr(get_settings(), "instagram_provider_mode", "disabled")
    assert connhealth.run_once(dfw.get_sessionmaker()) == {"skipped": "provider_not_simulated"}


# ------------------------------------------------------------- T5-17 cross-client, forged ids, log secrets
def test_t5_17_forged_and_foreign_messages_change_nothing(world, session_for, sim, monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    _s, _cid, _d, (pid,) = dfw.scheduled_posts(world, session_for, sim, 1, minute=30)
    rig.set(_due(29))
    rig.sweep()
    rig.relay()
    ((good, _),) = rig.sent
    rig.sent = []
    other = str(world.clients["b"].id)
    forged = [
        {**good, "client_id": other},                                       # right action, wrong tenant
        {**good, "action_id": str(uuid.uuid4())},                           # unknown action
        {**good, "caption": "hi"},                                          # extra data
        {**good, "seq": "1"}, {**good, "seq": 0}, {**good, "seq": True},    # bad sequences
        {**good, "v": 2}, {"action_id": good["action_id"]}, "not a dict", None, [],
        {**good, "action_id": "../../etc/passwd"},
        {**good, "seq": 2},                                                 # future sequence
    ]
    outs = [worker.handle(rig.factory, f, "w") for f in forged]
    assert set(outs) == {"ignored"}
    rows = [r.outcome for r in db.execute(select(DispatchDelivery).order_by(DispatchDelivery.received_at)).scalars()]
    assert rows.count("foreign_client") == 1 and rows.count("unknown_action") == 1
    assert rows.count("malformed") == 10 and rows.count("stale_sequence") == 1
    foreign = db.execute(select(DispatchDelivery).where(DispatchDelivery.outcome == "foreign_client")).scalar_one()
    assert foreign.client_id is None                   # nothing about the real owner is attributed to it
    act = dfw.actions(db, pid)[0]
    assert act.status == "QUEUED" and act.fence == 0 and dfw.post(db, pid).status == "QUEUED"
    assert worker.handle(rig.factory, good, "w") == "completed"


def test_t5_17_logs_and_status_carry_ids_and_codes_only(world, session_for, sim, monkeypatch, db, caplog):
    rig = dfw.enable(monkeypatch)
    secret = "s3cr3t-" + uuid.uuid4().hex
    monkeypatch.setattr(get_settings(), "dispatch_broker_url",
                        __import__("pydantic").SecretStr(f"redis://:{secret}@redis:6379/0"))
    d = dfw.destination(world, session_for, sim)
    pid = dfw.schedule_at(d, _due(30), caption="CAPTION-MUST-NOT-BE-LOGGED")["id"]
    from flipos_instagram.logredact import install
    install()
    caplog.set_level(logging.DEBUG)
    rig.set(_due(30))
    monkeypatch.setattr(rig, "broker_down", True)
    rig.sweep()
    rig.relay()                                  # failure path logs too
    rig.broker_down = False
    rig.advance(minutes=1)
    rig.pump(3)
    logging.getLogger("flipos.dispatch").warning("broker at redis://:%s@redis:6379/0", secret)
    text_ = caplog.text + "\n".join(r.getMessage() for r in caplog.records)
    assert secret not in text_ and "CAPTION-MUST-NOT-BE-LOGGED" not in text_
    assert str(pid) not in text_ or "action=" in text_
    assert redact(f"redis://:{secret}@redis:6379/0") == "redis://:[redacted]@redis:6379/0"
    assert redact(f"rediss://user:{secret}@h/0") == "rediss://user:[redacted]@h/0"
    st = d.s.client.get(f"/api/clients/{d.cid}/dispatch").text
    assert secret not in st and "CAPTION" not in st
    import json
    payloads = [json.dumps(p) for p, _ in rig.sent]
    assert all("CAPTION" not in p for p in payloads)
    assert dfw.post(db, pid).status in ("PREPARED", "AWAITING_PUBLISHER")


# ------------------------------------------------------------------------------ T5-20 repeated failures
def test_t5_20_recoverable_failures_back_off_then_need_review_and_are_never_redriven(world, session_for, sim,
                                                                                   monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    s = get_settings()
    monkeypatch.setattr(s, "dispatch_prepare_lead_image", 3000)          # room for every retry before due
    _s, _c, _d, (pid,) = dfw.scheduled_posts(world, session_for, sim, 1, minute=59)
    calls = []

    def flaky(*a, **k):
        calls.append(1)
        raise worker.Recoverable("storage_unavailable")

    monkeypatch.setattr(worker, "prepare", flaky)
    rig.set(_due(10))
    waits = []
    for _ in range(12):
        rig.pump()
        act = dfw.actions(db, pid)[0]
        if act.status == "RETRY_WAIT" and act.next_attempt_at:
            w = (act.next_attempt_at - rig.clock.at).total_seconds()
            cap = min(s.dispatch_backoff_max_seconds, s.dispatch_backoff_base_seconds * 2 ** (act.attempts - 1))
            assert max(1.0, cap / 2) - 1e-6 <= w <= max(1.0, cap) + 1e-6, (w, cap)
            waits.append(w)
            rig.set(act.next_attempt_at)
    act = dfw.actions(db, pid)[0]
    p = dfw.post(db, pid)
    assert act.status == "EXHAUSTED" and act.attempts == s.dispatch_max_attempts == len(calls)
    assert p.status == "NEEDS_REVIEW" and p.dispatch_reason == "storage_unavailable"
    assert len(waits) == s.dispatch_max_attempts - 1
    rig.set(_due(500))
    rig.pump(3)
    rig.watchdog()
    assert len(calls) == s.dispatch_max_attempts and dfw.post(db, pid).status == "NEEDS_REVIEW"
    assert dfw.get(dfw.Dest(_s, _c, _d, ""), pid)["dispatch"]["last_error_code"] == "storage_unavailable"


def test_t5_20_lost_deliveries_are_bounded_then_need_review(world, session_for, sim, monkeypatch, db):
    rig = dfw.enable(monkeypatch)
    s = get_settings()
    monkeypatch.setattr(s, "dispatch_prepare_lead_image", 3500)
    _s, _c, _d, (pid,) = dfw.scheduled_posts(world, session_for, sim, 1, minute=59)
    rig.drop = True                                    # Redis accepts every message and loses it
    rig.set(_due(2))
    for _ in range(s.dispatch_max_deliveries + 2):
        rig.pump()
        rig.advance(seconds=s.dispatch_delivery_deadline_seconds + 1)
        rig.watchdog()
        rig.advance(seconds=s.dispatch_backoff_max_seconds + 1)
    act = dfw.actions(db, pid)[0]
    assert act.status == "EXHAUSTED" and act.deliveries == s.dispatch_max_deliveries
    assert dfw.post(db, pid).status == "NEEDS_REVIEW" and dfw.post(db, pid).dispatch_reason == "delivery_exhausted"
    sent = db.execute(select(func.count()).select_from(DispatchOutbox).where(DispatchOutbox.status == "SENT")).scalar_one()
    assert sent == s.dispatch_max_deliveries


def test_dispatch_permissions_viewer_reads_only_admin_pauses():
    from flipos_instagram.domain.permissions import role_allows

    roles = ("viewer", "editor", "approver", "admin")
    assert [r for r in roles if role_allows(r, "dispatch.read")] == list(roles)
    assert [r for r in roles if role_allows(r, "dispatch.pause")] == ["admin"]
