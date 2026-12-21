"""Prompt 5 LIVE proofs (T5-08 measured, T5-10, T5-11, T5-12): real PostgreSQL, a real private Redis
server, real Celery worker processes and real sweep/relay/watchdog processes, real database time.
No eager Celery, no SQLite, no in-process broker. A worker is killed with SIGKILL; Redis is hard-stopped
(everything in it is lost) and restarted.

Posts are created through the real API, then a test fixture moves ``scheduled_at`` to a few seconds from
database time (the Phase 4 API rightly refuses times less than 5 minutes ahead; waiting minutes per test
would add nothing). Preparation lead for images is 3 s in these processes.
"""

from __future__ import annotations

import json
import statistics
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from flipos_instagram.models import DispatchAction, DispatchDelivery, DispatchExecution, DispatchOutbox, ScheduledPost
from tests.support import dispatchflow as dfw
from tests.support import dispatchrig
from tests.support.dispatchrig import wait_for

DIAG = Path(__file__).resolve().parents[2] / ".test-diagnostics"


@pytest.fixture
def live():
    rig = dispatchrig.make()
    rig.start_redis()
    yield rig
    rig.stop()


@pytest.fixture
def make_live():
    rigs = []

    def _make(**env):
        rig = dispatchrig.make(**env)
        rig.start_redis()
        rigs.append(rig)
        return rig

    yield _make
    for r in rigs:
        r.stop()


def _posts(world, session_for, sim, n, *, client="a", who="alice", username="acme_roastery_sim", person="avery"):
    d = dfw.destination(world, session_for, sim, who=who, client=client, username=username, person=person)
    far = dfw.T0 + timedelta(days=2)
    return d, [dfw.schedule_at(d, far, caption=f"live {i}")["id"] for i in range(n)]


def _retime(db, ids, *seconds_from_now):
    """Fixture: move each post's due instant to database time + s (keeps next_action_at in step)."""
    for pid, s in zip(ids, seconds_from_now, strict=True):
        db.execute(text("UPDATE scheduled_posts SET scheduled_at = clock_timestamp() + make_interval(secs => :s), "
                        "next_action_at = clock_timestamp() + make_interval(secs => :s) WHERE id = :p"),
                   {"s": s, "p": pid})
    db.commit()


def _ready(db, rig, *components):
    """Wait until each named component's heartbeat says it is running (processes are up and connected)."""
    def ok():
        db.expire_all()
        rows = dict(db.execute(text("SELECT component, state FROM dispatch_heartbeats")).all())
        return all(rows.get(c) == "running" for c in components) and rows
    return wait_for(ok, 90, rig, what=f"heartbeats {components}")


def _statuses(db, ids) -> dict:
    db.expire_all()
    return {str(r[0]): r[1] for r in db.execute(select(ScheduledPost.id, ScheduledPost.status)
                                                .where(ScheduledPost.id.in_([uuid.UUID(i) for i in ids])))}


def _all(db, ids, status):
    st = _statuses(db, ids)
    return st if set(st.values()) == {status} else False


def _exec_counts(db, ids) -> dict:
    rows = db.execute(select(DispatchExecution.post_id, DispatchExecution.step, func.count())
                      .where(DispatchExecution.post_id.in_([uuid.UUID(i) for i in ids]))
                      .group_by(DispatchExecution.post_id, DispatchExecution.step)).all()
    return {(str(p), s): n for p, s, n in rows}


def _no_secrets_in_logs(rig):
    for p in rig.procs:
        body = p.log.read_text(errors="replace")
        assert rig.redis_password not in body, f"broker password leaked in {p.name} log"
        assert "live 0" not in body and "CAPTION" not in body


# ------------------------------------------------------------------------- T5-12 real-time due gate
def test_t5_12_real_processes_prepare_early_and_hand_off_at_database_due_time(world, session_for, sim, db, live):
    _d, ids = _posts(world, session_for, sim, 4)
    live.start_loops()
    live.start_worker()
    _ready(db, live, "sweep", "relay", "watchdog", "worker")
    _retime(db, ids, 8, 9, 10, 11)
    wait_for(lambda: _all(db, ids, "AWAITING_PUBLISHER"), 90, live, what="handoff of every post")
    db.expire_all()
    for pid in ids:
        p = db.execute(select(ScheduledPost).where(ScheduledPost.id == uuid.UUID(pid))).scalar_one()
        assert p.prepared_at < p.scheduled_at <= p.handed_off_at, (p.prepared_at, p.scheduled_at, p.handed_off_at)
        assert (p.handed_off_at - p.scheduled_at).total_seconds() < 10
        assert p.provider_container_id is None and p.provider_media_id is None and p.published_at is None
    assert set(_exec_counts(db, ids).values()) == {1} and len(_exec_counts(db, ids)) == 8
    keys = live.redis_keys()
    assert keys and all(k.startswith(live.prefix) for k in keys), keys       # every key is namespaced
    _no_secrets_in_logs(live)


# ----------------------------------------------------------------------------- T5-10 worker kill
def test_t5_10_sigkilled_worker_mid_preparation_is_recovered_exactly_once(world, session_for, sim, db, live):
    _d, (pid,) = _posts(world, session_for, sim, 1)
    live.faults([{"point": "worker.prepare", "action": "sleep:60", "match": {"step": "PREPARE"}, "times": 1}])
    live.start_loops()
    w1 = live.start_worker("worker-1")
    _ready(db, live, "sweep", "relay", "watchdog", "worker")
    _retime(db, [pid], 6)
    wait_for(lambda: _statuses(db, [pid])[pid] == "PREPARING", 60, live, what="claim by worker-1")
    # mid-preparation = the injected sleep has begun (its rule is used up); killing earlier would leave the rule to worker-2
    wait_for(lambda: '"times": -1' in live.fault_file.read_text(), 10, live, step=0.05, what="worker-1 preparing")
    live.kill(w1)                                            # SIGKILL mid-preparation
    assert not w1.alive() and _statuses(db, [pid])[pid] == "PREPARING"
    live.start_worker("worker-2")
    wait_for(lambda: _all(db, [pid], "AWAITING_PUBLISHER"), 90, live, what="recovery after the kill")
    db.expire_all()
    prep = db.execute(select(DispatchAction).where(DispatchAction.post_id == uuid.UUID(pid),
                                                   DispatchAction.step == "PREPARE")).scalar_one()
    assert prep.status == "SUCCEEDED" and prep.fence >= 2 and prep.attempts >= 2 and prep.deliveries >= 2
    assert _exec_counts(db, [pid]) == {(pid, "PREPARE"): 1, (pid, "HANDOFF"): 1}
    events = list(db.execute(text("SELECT event_type FROM publish_audit_logs WHERE post_id = :p"),
                             {"p": pid}).scalars())
    assert "dispatch.claim_recovered" in events
    _no_secrets_in_logs(live)


# ------------------------------------------------------------------------------ T5-11 Redis outage
def test_t5_11_redis_hard_stop_loses_messages_and_everything_still_completes_once(world, session_for, sim, db,
                                                                                    live):
    _d, ids = _posts(world, session_for, sim, 5)
    sent_first, during = ids[:3], ids[3:]
    loops = live.start_loops()                               # no worker yet: messages sit in Redis
    _ready(db, live, "sweep", "relay", "watchdog")
    _retime(db, sent_first, 5, 5, 6)
    _retime(db, during, 30, 31)
    wait_for(lambda: db.execute(select(func.count()).select_from(DispatchOutbox).where(
        DispatchOutbox.status == "SENT")).scalar_one() >= 3, 60, live, what="three messages sent to Redis")
    live.stop_redis()                                        # hard stop: the three messages are gone
    wait_for(lambda: db.execute(select(func.count()).select_from(DispatchOutbox).where(
        DispatchOutbox.last_error_code == "broker_unavailable")).scalar_one() >= 1, 90, live,
        what="relay send failures while Redis is down")
    assert all(p.alive() for p in loops.values())            # no crash, no restart loop
    db.expire_all()
    assert set(_statuses(db, during).values()) <= {"QUEUED", "PENDING"}
    live.start_redis()                                       # same port and password, empty
    live.start_worker()
    wait_for(lambda: _all(db, ids, "AWAITING_PUBLISHER"), 150, live, what="every post after the outage")
    counts = _exec_counts(db, ids)
    assert len(counts) == 10 and set(counts.values()) == {1}
    db.expire_all()
    lost = db.execute(select(DispatchAction).where(DispatchAction.post_id.in_([uuid.UUID(i) for i in sent_first]),
                                                   DispatchAction.step == "PREPARE")).scalars().all()
    assert all(a.delivery_seq >= 2 for a in lost)            # re-armed by the watchdog, not by Redis
    _no_secrets_in_logs(live)


# ------------------------------------------------------------------------ T5-08 measured fairness
def test_t5_08_measured_schedule_to_claim_and_to_handoff_with_two_clients(world, session_for, sim, db, make_live):
    rig = make_live(DISPATCH_SWEEP_PER_CLIENT=5, DISPATCH_INFLIGHT_PER_CLIENT=3)
    db.execute(text("UPDATE client_accounts SET requires_approval = false WHERE id = :c"),
               {"c": str(world.clients["b"].id)})
    db.commit()
    _big, big = _posts(world, session_for, sim, 24)
    _small, small = _posts(world, session_for, sim, 3, client="b", who="carol", username="acme_newhandle_sim",
                           person="morgan")
    rig.start_loops()
    rig.start_worker("worker-1")
    rig.start_worker("worker-2")
    _ready(db, rig, "sweep", "relay", "watchdog", "worker")
    _retime(db, big + small, *([12] * 27))
    wait_for(lambda: _all(db, big + small, "AWAITING_PUBLISHER"), 240, rig, what="all 27 handoffs")
    db.expire_all()
    rows = db.execute(select(ScheduledPost.id, ScheduledPost.client_id, ScheduledPost.scheduled_at,
                             ScheduledPost.handed_off_at, DispatchAction.first_claimed_at)
                      .join(DispatchAction, (DispatchAction.post_id == ScheduledPost.id)
                            & (DispatchAction.step == "PREPARE"))
                      .where(ScheduledPost.id.in_([uuid.UUID(i) for i in big + small]))).all()
    lead = 3.0

    def stats(vals):
        v = sorted(vals)
        return {"n": len(v), "p50": round(statistics.median(v), 3),
                "p95": round(v[min(len(v) - 1, round(0.95 * (len(v) - 1)))], 3), "max": round(v[-1], 3)}

    by = {}
    for _pid, cid, due, handed, claimed in rows:
        key = "small" if str(cid) == str(world.clients["b"].id) else "big"
        by.setdefault(key, {"claim": [], "handoff": []})
        by[key]["claim"].append((claimed - (due - timedelta(seconds=lead))).total_seconds())
        by[key]["handoff"].append((handed - due).total_seconds())
    report = {k: {m: stats(v) for m, v in d.items()} for k, d in by.items()}
    report["settings"] = {"sweep_per_client": 5, "inflight_per_client": 3, "workers": 2, "pool": "solo",
                          "prepare_lead_s": lead, "posts": {"big": len(big), "small": len(small)}}
    DIAG.mkdir(exist_ok=True)
    (DIAG / "t5-08-latency.json").write_text(json.dumps(report, indent=2))
    print("T5-08 latency (seconds):", json.dumps(report))
    assert report["small"]["claim"]["max"] <= report["big"]["claim"]["max"]
    assert report["small"]["claim"]["max"] <= report["big"]["claim"]["p50"] + 2.0      # not starved
    assert all(v >= 0 for d in by.values() for v in d["handoff"])                     # never early
    deliveries = db.execute(select(func.count()).select_from(DispatchDelivery)
                            .where(DispatchDelivery.outcome == "claimed")).scalar_one()
    assert deliveries >= 54
