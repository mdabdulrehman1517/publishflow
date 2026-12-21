"""Prompt 6 LIVE proofs with REAL processes (no in-process shortcuts):

* a private Redis server, real Celery worker processes, real sweep/relay/watchdog processes (Prompt 5 rig),
* the real API process (uvicorn) serving scoped, signed internal media delivery over HTTP,
* the real LOCAL simulator process (uvicorn ``meta_sim.app``) with its durable ledger file; it fetches
  every media item over HTTP and hashes it, and keeps its own request/effect counters.

Every remote count asserted here is read from the simulator process's ledger. Workers are killed with a
real ``os._exit(137)`` (fault file) or SIGKILL; Redis is hard-stopped and restarted (all messages lost).
Posts are created through the API, then a fixture moves ``scheduled_at`` to a few seconds after database
time (the API rightly refuses < 5 minutes; waiting would add nothing). Nothing here can reach Meta.
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from flipos_instagram.models import DispatchAction, PublishEvidence, PublishIntent, ScheduledPost
from flipos_instagram.settings import get_settings
from tests.support import dispatchflow as dfw
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf
from tests.support import publishflow as pf
from tests.support import publishrig
from tests.support.dispatchrig import wait_for

FAR = dfw.T0 + timedelta(days=2)


@pytest.fixture
def prig(monkeypatch):
    monkeypatch.setattr(get_settings(), "instagram_provider_mode", "simulated")
    rig = publishrig.PublishRig()
    rig.base.start_redis()
    rig.start_api()
    rig.start_sim()
    yield rig
    rig.stop()


@pytest.fixture
def live_sim(prig):
    return prig.harness()


def _retime(db, ids, *seconds):
    for pid, s in zip(ids, seconds, strict=True):
        db.execute(text("UPDATE scheduled_posts SET scheduled_at = clock_timestamp() + make_interval(secs => :s), "
                        "next_action_at = clock_timestamp() + make_interval(secs => :s) WHERE id = :p"),
                   {"s": s, "p": pid})
    db.commit()


def _ready(db, rig, *components):
    seen = {}

    def ok():
        db.expire_all()
        rows = dict(db.execute(text("SELECT component, state FROM dispatch_heartbeats")).all())
        seen.update(rows)
        return all(rows.get(c) == "running" for c in components) and rows
    try:
        return wait_for(ok, 90, rig, what=f"heartbeats {components}")
    except AssertionError as e:
        raise AssertionError(f"heartbeat rows seen: {seen}\n{e}") from None


def _post(db, pid) -> ScheduledPost:
    db.expire_all()
    return db.execute(select(ScheduledPost).where(ScheduledPost.id == uuid.UUID(pid))).scalar_one()


def _status(db, pid) -> str:
    return _post(db, pid).status


def _no_leaks(prig, *captions: str) -> None:
    body = prig.logs_text()
    assert body.strip(), "the processes logged nothing at all"
    assert prig.base.redis_password not in body, "broker password leaked"
    for c in captions:
        assert c not in body, "caption leaked into a log"
    assert not re.search(r"(sig|exp|signature|access_token|code|state)=(?!\[redacted\])[A-Za-z0-9_\-.%]{6,}", body), \
        "an unredacted query secret reached a log"
    assert "Bearer " not in body and "<html" not in body.lower()


# ============================== T6-22 / T6-01 (live): commit, drop, worker death, Redis restart, reconcile
def test_t6_22_live_commit_then_drop_kill_worker_restart_redis_reconciles_once(world, session_for, db, prig,
                                                                                live_sim):
    d = dfw.destination(world, session_for, live_sim)
    caption = "LIVE-CAPTION-7f3a do not log"
    pid = dfw.schedule_at(d, FAR, caption=caption)["id"]
    prig.sim_faults({"op": "publish", "mode": "commit_then_drop", "times": 1})
    # the worker dies right after its single publish request returned (connection dropped), before recording
    prig.base.faults([{"point": "worker.after_send", "action": "exit", "match": {"step": "PUBLISH"}, "times": 1}])
    prig.base.start_loops()
    w1 = prig.base.start_worker("worker-1")
    _ready(db, prig.base, "sweep", "relay", "watchdog", "worker")
    _retime(db, [pid], 8)
    wait_for(lambda: not w1.alive(), 120, prig.base, what="worker-1 to die after the send")
    c = prig.counts()
    assert (c["publish_requests"], c["accepted"], c["committed"]) == (1, 1, 1), c
    db.expire_all()
    intent = db.execute(select(PublishIntent).where(PublishIntent.post_id == uuid.UUID(pid))).scalar_one()
    assert intent.status == "SENDING" and _status(db, pid) == "PUBLISHING"
    prig.base.stop_redis()                                   # every queued message is lost
    time.sleep(1.5)
    prig.base.start_redis()
    prig.base.start_worker("worker-2")
    wait_for(lambda: _status(db, pid) in ("PUBLISHED",), 150, prig.base, what="read-only reconciliation")
    post = _post(db, pid)
    led = prig.ledger()
    (publication,) = led["publications"]
    assert post.provider_media_id == "sim:" + publication["media_id"]
    assert "sim:" + publication["container"] == intent.provider_container_id      # the SAME container
    c = prig.counts()
    assert (c["publish_requests"], c["committed"]) == (1, 1), c                      # one POST, one effect
    db.expire_all()
    intent = db.execute(select(PublishIntent).where(PublishIntent.post_id == uuid.UUID(pid))).scalar_one()
    assert intent.status == "CONFIRMED" and intent.committed_at >= post.scheduled_at
    ev = db.execute(select(PublishEvidence).where(PublishEvidence.post_id == uuid.UUID(pid),
                                                  PublishEvidence.authoritative.is_(True))).scalars().all()
    assert [e.kind for e in ev] == ["RECONCILE_READ"]
    assert len(db.execute(select(DispatchAction).where(DispatchAction.post_id == uuid.UUID(pid),
                                                       DispatchAction.step == "PUBLISH")).scalars().all()) == 1
    assert dfw.get(d, pid)["dispatch"]["label"].startswith("Published in simulation")   # view after the restart
    fetch = [e for e in led["log"] if e["op"] == "media_fetch"]
    sha = db.execute(text("SELECT sha256 FROM upload_assets WHERE id = :a"), {"a": d.asset}).scalar_one()
    assert [(e["ok"], e["sha256"]) for e in fetch] == [(True, sha)]                   # real HTTP fetch + hash
    _no_leaks(prig, caption)


# ============================== T6-02 / T6-16 (live): paused sender loses authority, nothing is sent
def test_t6_16_live_sender_stalls_after_intent_watchdog_abandons_and_resumed_sender_withholds(
        world, session_for, db, prig, live_sim):
    d = dfw.destination(world, session_for, live_sim)
    pid = dfw.schedule_at(d, FAR, caption="live stall")["id"]
    prig.base.faults([{"point": "worker.after_intent", "action": "sleep:9", "match": {"step": "PUBLISH"},
                       "times": 1}])                     # longer than the 5 s lease
    prig.base.start_loops()
    prig.base.start_worker("worker-1")
    prig.base.start_worker("worker-2")
    _ready(db, prig.base, "sweep", "relay", "watchdog", "worker")
    _retime(db, [pid], 6)

    def settled():
        db.expire_all()
        i = db.execute(select(PublishIntent).where(PublishIntent.post_id == uuid.UUID(pid))).scalar_one_or_none()
        return i is not None and i.status in ("ABANDONED", "WITHHELD") and _status(db, pid) == "UNKNOWN_PUBLISH" and i
    intent = wait_for(settled, 90, prig.base, what="the stalled sender to lose its permit")
    time.sleep(6)                                            # the resumed sender reaches its gate, more reads
    assert prig.counts()["publish_requests"] == 0          # provably unsent: no request ever left
    post = _post(db, pid)
    assert post.status == "UNKNOWN_PUBLISH" and post.publish_stage in ("abandoned_unsent", "withheld_unsent")
    assert intent.status in ("ABANDONED", "WITHHELD")
    _no_leaks(prig, "live stall")


# ============================== T6-25 (live): every format through real processes, then a restart
def test_t6_25_live_image_reel_story_and_mixed_carousel_publish_once_each(world, session_for, db, prig, live_sim):
    d = dfw.destination(world, session_for, live_sim)
    image = dfw.schedule_at(d, FAR, caption="live image")["id"]
    reel = pf.schedule(d, "REEL", [pf.video_asset(d, "REEL")], caption="live reel", due=FAR)["id"]
    story = pf.schedule(d, "STORY", [pf.image_asset(d, "STORY")], caption="", due=FAR)["id"]
    sq = mf.upload(d.s, d.cid, fx.video(960, 960, 3.5), "video/mp4", "CAROUSEL", filename="sq.mp4")["asset"]["id"]
    kids = [pf.image_asset(d, "CAROUSEL", 1), sq, pf.image_asset(d, "CAROUSEL", 3)]
    car = pf.schedule(d, "CAROUSEL", kids, caption="live carousel", due=FAR)["id"]
    ids = [image, reel, story, car]
    loops = prig.base.start_loops()
    w = prig.base.start_worker("worker-1")
    _ready(db, prig.base, "sweep", "relay", "watchdog", "worker")
    started = time.monotonic()
    _retime(db, ids, 12, 14, 12, 16)                        # the browser session is not used again until the end
    wait_for(lambda: all(_status(db, p) == "PUBLISHED" for p in ids), 240, prig.base, what="all four formats")
    elapsed = time.monotonic() - started
    led = prig.ledger()
    parents = {}
    for p in ids:
        rows = db.execute(text("SELECT ordinal, provider_container_id FROM publish_containers WHERE post_id = :p "
                               "AND status = 'PUBLISHED'"), {"p": p}).all()
        assert [r[0] for r in rows] == [0], (p, rows)                          # only the parent published
        parents[p] = rows[0][1].removeprefix("sim:")
    assert sorted(x["container"] for x in led["publications"]) == sorted(parents.values())
    c = prig.counts()
    assert (c["publish_requests"], c["committed"]) == (4, 4), c
    assert c["fetches"] == 6 and c["fetch_failures"] == 0, c                     # 1 + 1 + 1 + 3 media items
    for p in ids:
        post = _post(db, p)
        assert post.published_at is not None and post.publish_barrier_at >= post.scheduled_at   # never early
    # restart every process: outcomes stay, nothing more is sent
    for proc in (*loops.values(), w):
        prig.base.kill(proc)
    prig.base.start_loops()
    prig.base.start_worker("worker-2")
    time.sleep(6)
    assert prig.counts()["publish_requests"] == 4 and all(_status(db, p) == "PUBLISHED" for p in ids)
    for p in ids:
        assert dfw.get(d, p)["dispatch"]["label"].startswith("Published in simulation")
    print(f"T6-25 live: 4 posts, schedule->all published {elapsed:.1f}s (n=1 run)")
    _no_leaks(prig, "live image", "live reel", "live carousel")


# ============================== T6-27 (live): flag off -> handoffs wait; flag on -> history never sent
def test_t6_27_live_flag_off_then_on_history_never_sent_and_crash_after_handoff(world, session_for, db, prig,
                                                                                 live_sim):
    d = dfw.destination(world, session_for, live_sim)
    old = dfw.schedule_at(d, FAR, caption="historical")["id"]
    new = dfw.schedule_at(d, FAR, caption="fresh")["id"]
    prig.base.env_overrides["PUBLISH_SIMULATION_ENABLED"] = "false"
    loops = prig.base.start_loops()
    w = prig.base.start_worker("worker-off")
    _ready(db, prig.base, "sweep", "relay", "watchdog", "worker")
    _retime(db, [old], 4)
    wait_for(lambda: _status(db, old) == "AWAITING_PUBLISHER", 90, prig.base, what="Phase 5 handoff, flag off")
    time.sleep(3)
    assert prig.counts() == {k: 0 for k in prig.counts()}                         # simulator untouched
    for proc in (*loops.values(), w):
        prig.base.kill(proc)
    prig.base.env_overrides["PUBLISH_SIMULATION_ENABLED"] = "true"
    # crash immediately after the NEW post's handoff commits (before the worker acks): no duplicate work
    prig.base.faults([{"point": "worker.before_complete", "action": "exit", "match": {"step": "HANDOFF",
                                                                                      "post_id": new}, "times": 1}])
    prig.base.start_loops()
    w1 = prig.base.start_worker("worker-on-1")
    _retime(db, [new], 8)
    wait_for(lambda: not w1.alive(), 90, prig.base, what="crash at the new handoff")
    prig.base.start_worker("worker-on-2")
    wait_for(lambda: _status(db, new) == "PUBLISHED", 120, prig.base, what="new schedule published")
    time.sleep(4)
    o = _post(db, old)
    assert o.status == "AWAITING_PUBLISHER" and o.publish_mode is None                 # never sent, never MISSED
    c = prig.counts()
    assert (c["publish_requests"], c["committed"]) == (1, 1), c
    n = db.execute(text("SELECT step, count(*) FROM dispatch_executions WHERE post_id = :p GROUP BY step"),
                   {"p": new}).all()
    assert dict(n).get("HANDOFF") == 1 and dict(n).get("PREPARE") == 1, n
