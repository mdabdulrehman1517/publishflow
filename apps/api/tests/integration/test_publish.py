"""Prompt 6: simulated publishing through the real dispatcher path (in-process; see tests/support/publishflow.py).

Every remote count asserted here is read from the SIMULATOR's own ledger (requests received, publish writes
accepted, publications committed), never from the application database. Nothing here can reach Meta: the
publish client is the simulator client, egress is allow-listed, and live mode is refused. Real processes,
sockets, Redis and kills are exercised in test_publish_live.py and scripts/e2e-publish.sh.
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from flipos_instagram.dispatch import publisher, worker
from flipos_instagram.models import ClientAccount, DispatchAction, PublishEvidence, ScheduledPost, UploadAsset
from flipos_instagram.providers import publishing as pub
from flipos_instagram.settings import get_settings
from tests.support import dispatchflow as dfw
from tests.support import publishflow as pf
from tests.support import schedflow

DUE = pf.DUE
GRACE = timedelta(seconds=600)


@pytest.fixture
def ps(sim, monkeypatch):
    p = pf.enable(monkeypatch, sim)
    yield p
    pf.disable()


def _image(world, session_for, sim, caption="simulated post", due=DUE, **kw):
    d = dfw.destination(world, session_for, sim, **kw)
    return d, pf.schedule(d, "FEED_IMAGE", [d.asset], caption=caption, due=due)["id"]


def _two(world, session_for, sim, due2, caption="simulated post"):
    """Two posts on the SAME destination, both scheduled up front (scheduling needs a time 5 minutes ahead)."""
    d, pid = _image(world, session_for, sim, caption=caption)
    return d, pid, pf.schedule(d, "FEED_IMAGE", [d.asset], caption="second", due=due2)["id"]


def _api_post(d, pid, suffix: str, body: dict):
    return d.s.client.post(f"/api/clients/{d.cid}/drafts/{pid}/{suffix}", headers=d.s.h(), json=body)


def _reconcile(d, pid):
    v = dfw.get(d, pid)["version"]
    return _api_post(d, pid, "reconcile", {"expected_version": v, "note": "operator check"})


def _reads(ps, db, pid, n: int) -> None:
    for _ in range(n):
        ps.tick()
        ps.rig.advance(seconds=31)


def _publish_action(db, pid) -> DispatchAction:
    (a,) = pf.provider_actions(db, pid, "PUBLISH")
    return a


# ======================================================================== T6-13 formats, exact payloads
def test_t6_13_feed_image_publishes_once_at_or_after_due(world, session_for, sim, ps, db):
    d, pid = _image(world, session_for, sim)
    ps.rig.set(DUE - timedelta(seconds=90))             # inside the 120 s image preparation lead
    ps.ready(db, pid)
    for _ in range(4):                                  # containers are prepared early, never published early
        ps.tick()
    post = dfw.post(db, pid)
    assert post.status == "PREPARED" and post.publish_mode == "simulated", (post.status, post.publish_stage)
    assert [c.status for c in pf.containers(db, pid)] == ["FINISHED"]
    assert ps.counts()["publish_requests"] == 0
    ps.rig.set(DUE - timedelta(microseconds=1))         # a clock one tick early publishes nothing
    ps.tick(3)
    assert ps.counts()["publish_requests"] == 0
    ps.rig.set(DUE)
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=8) == "PUBLISHED"
    post = dfw.post(db, pid)
    assert post.provider_media_id.startswith("sim:") and post.published_at >= post.scheduled_at
    c = ps.counts()
    assert (c["publish_requests"], c["accepted"], c["committed"]) == (1, 1, 1)
    assert c["fetches"] == 1 and c["fetch_failures"] == 0
    (create,) = ps.log("create")
    assert create["params"] == ["caption", "image_url"] and create["account"] == post.target_account_id[4:]
    assert create["caption_sha256"] == hashlib.sha256(b"simulated post").hexdigest()
    (fetch,) = ps.log("media_fetch")
    asset = db.get(UploadAsset, uuid.UUID(d.asset))
    assert fetch["ok"] and fetch["sha256"] == asset.sha256 and fetch["bytes"] == asset.byte_size
    (req,) = ps.log("publish")
    assert req["params"] == ["creation_id"] and "sim:" + req["container"] == pf.containers(db, pid)[0].provider_container_id
    view = dfw.get(d, pid)["dispatch"]
    assert view["label"].startswith("Published in simulation") and view["tone"] == "success"
    assert view["intent"]["status"] == "CONFIRMED" and view["simulated"] is True and not view["can_reconcile"]
    for _ in range(4):                                  # nothing more happens, ever
        ps.tick()
        ps.rig.advance(seconds=60)
        ps.rig.watchdog()
    assert ps.counts()["publish_requests"] == 1 and ps.counts()["create_requests"] == 1


def test_t6_13_reel_story_and_mixed_carousel_exact_requests(world, session_for, sim, ps, db):
    d = dfw.destination(world, session_for, sim)
    reel = pf.schedule(d, "REEL", [pf.video_asset(d, "REEL")], caption="reel caption")["id"]
    story = pf.schedule(d, "STORY", [pf.image_asset(d, "STORY")], caption="")["id"]
    kids = [pf.image_asset(d, "CAROUSEL", 1), pf.video_asset(d, "CAROUSEL"), pf.image_asset(d, "CAROUSEL", 3)]
    # 960x960 video for the carousel (4:5..1.91 rule); swap it in for the 540x960 one
    from tests.support import media_fixtures as fx
    from tests.support import mediaflow as mf
    r = mf.upload(d.s, d.cid, fx.video(960, 960, 3.5), "video/mp4", "CAROUSEL", filename="sq.mp4")
    kids[1] = r["asset"]["id"]
    car = pf.schedule(d, "CAROUSEL", kids, caption="carousel caption")["id"]
    ps.rig.set(DUE - timedelta(seconds=100))
    for pid in (reel, story, car):
        ps.ready(db, pid)
    ps.rig.set(DUE)
    for pid in (reel, story, car):
        assert ps.until(db, pid, {"PUBLISHED"}, rounds=10) == "PUBLISHED", pid
    creates = ps.log("create")
    by_type = {}
    for e in creates:
        by_type.setdefault((e.get("media_type"), e.get("is_carousel_item")), []).append(e)
    assert by_type[("REELS", None)][0]["params"] == ["caption", "media_type", "video_url"]
    assert by_type[("STORIES", None)][0]["params"] == ["image_url", "media_type"]          # no caption field
    items = [e for e in creates if e.get("is_carousel_item") == "true"]
    assert [sorted(e["params"]) for e in items] == [["image_url", "is_carousel_item"],
                                                    ["is_carousel_item", "media_type", "video_url"],
                                                    ["image_url", "is_carousel_item"]]
    (parent,) = by_type[("CAROUSEL", None)]
    assert parent["params"] == ["caption", "children", "media_type"]
    conts = pf.containers(db, car)
    child_ids = [c.provider_container_id[4:] for c in conts if c.ordinal > 0]
    assert parent["children"] == ",".join(child_ids)                                     # approved order
    led = ps.ledger()
    published = {p["container"] for p in led["publications"]}
    parents = {c.provider_container_id[4:] for pid in (reel, story, car) for c in pf.containers(db, pid) if c.ordinal == 0}
    assert published == parents and len(led["publications"]) == 3                       # one per parent, no child
    assert ps.counts()["publish_requests"] == 3


def test_t6_13_story_caption_is_refused_before_any_request(world, session_for, sim, ps, db):
    d = dfw.destination(world, session_for, sim)
    pid = pf.schedule(d, "STORY", [pf.image_asset(d, "STORY")], caption="stories show no caption")["id"]
    ps.rig.set(DUE - timedelta(seconds=100))
    assert ps.until(db, pid, {"NEEDS_REVIEW"}, rounds=6) == "NEEDS_REVIEW"
    assert dfw.post(db, pid).publish_reason == "story_caption_not_supported"
    assert ps.counts()["create_requests"] == 0 and ps.counts()["publish_requests"] == 0


# ============================================== T6-01 / T6-22 commit, drop, redeliver, reconcile by reads
def test_t6_01_commit_then_dropped_response_reconciles_the_same_container(world, session_for, sim, ps, db):
    d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    ps.faults({"op": "publish", "mode": "commit_then_drop", "times": 1})
    assert ps.until(db, pid, {"UNKNOWN_PUBLISH"}, rounds=6) == "UNKNOWN_PUBLISH"
    c = ps.counts()
    assert (c["publish_requests"], c["committed"]) == (1, 1)
    intent = pf.intent(db, pid)
    assert intent.status == "UNCERTAIN" and intent.outcome_code == "connection_dropped"
    a = _publish_action(db, pid)
    # redelivery of the old message, a brand-new sequence, the watchdog and a restarted sweep: nothing sends
    assert worker.handle(ps.rig.factory, pf.payload(a), "worker:redelivery") == "ignored"
    assert worker.handle(ps.rig.factory, pf.payload(a, seq=a.delivery_seq + 1), "worker:forged") == "ignored"
    ps.rig.watchdog()
    # the operator view says what happened, and every mutating route refuses
    view = dfw.get(d, pid)["dispatch"]
    assert view["label"].startswith("Quarantined: publish outcome unknown") and view["can_reconcile"]
    for action in ("cancel", "unschedule", "resolve_to_pending", "reschedule"):
        r = dfw.transition(d, pid, action)
        assert r.status_code == 409 and r.json()["error"]["code"] == "publish_in_flight", (action, r.text)
    assert dfw.edit(d, pid, "edit after send").status_code == 409
    ps.rig.set(DUE + GRACE + timedelta(minutes=5))       # past the deadline: reads still continue
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=4, step=timedelta(seconds=31)) == "PUBLISHED"
    post = dfw.post(db, pid)
    (publication,) = ps.ledger()["publications"]
    assert post.provider_media_id == "sim:" + publication["media_id"]
    assert publication["container"] == intent.provider_container_id[4:]
    ev = [e for e in pf.evidence(db, pid) if e.authoritative]
    assert [(e.kind, e.provider_status) for e in ev] == [("RECONCILE_READ", "PUBLISHED")]
    assert post.publish_evidence_id == ev[0].id
    assert pf.intent(db, pid).status == "CONFIRMED"
    assert ps.counts()["publish_requests"] == 1 and ps.counts()["committed"] == 1    # exactly one, end to end
    assert pf.reservations(db)[0].status == "CONSUMED"


# ============================================================ T6-02 worker death after intent / before send
def test_t6_02_death_after_intent_before_send_is_abandoned_unsent(world, session_for, sim, ps, db, monkeypatch):
    d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    pf.die_at(monkeypatch, "worker.after_intent")
    ps.tick()
    assert dfw.post(db, pid).status == "PUBLISHING" and pf.intent(db, pid).status == "COMMITTED"
    reads = ps.counts()["status_reads"]                  # container polls + the publish pre-flight read
    a = _publish_action(db, pid)
    assert worker.handle(ps.rig.factory, pf.payload(a), "worker:b") == "ignored"         # quarantined
    ps.rig.advance(seconds=31)
    assert ps.rig.watchdog().senders_lost == 1
    post = dfw.post(db, pid)
    assert post.status == "UNKNOWN_PUBLISH" and post.publish_stage == "abandoned_unsent"
    assert pf.intent(db, pid).status == "ABANDONED" and pf.reservations(db)[0].status == "RELEASED"
    _reads(ps, db, pid, 3)
    assert ps.counts()["publish_requests"] == 0 and ps.counts()["status_reads"] == reads   # provably unsent: no reads
    assert dfw.get(d, pid)["dispatch"]["label"].startswith("Held: the publish request was never sent")


def test_t6_02_death_after_send_authority_stays_uncertain(world, session_for, sim, ps, db, monkeypatch):
    """A fresh intent with an unobserved send remains UNCERTAIN. Here the worker died before the request
    left (zero effects in this controlled test); the protocol cannot assume that in general."""
    _d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    pf.die_at(monkeypatch, "worker.before_send")
    ps.tick()
    assert pf.intent(db, pid).status == "SENDING"
    ps.rig.advance(seconds=31)
    ps.rig.watchdog()
    post = dfw.post(db, pid)
    assert post.status == "UNKNOWN_PUBLISH" and post.publish_stage == "sender_lost"
    _reads(ps, db, pid, get_settings().publish_reconcile_max_reads + 2)
    post = dfw.post(db, pid)
    assert post.status == "UNKNOWN_PUBLISH" and post.publish_stage == "held_reconcile_exhausted"
    assert post.reconcile_reads == get_settings().publish_reconcile_max_reads
    assert pf.intent(db, pid).status == "UNCERTAIN" and pf.reservations(db)[0].status == "UNCERTAIN"
    assert ps.counts()["publish_requests"] == 0 and ps.counts()["committed"] == 0
    assert {e.outcome for e in pf.evidence(db, pid) if e.kind == "RECONCILE_READ"} == {"read_finished"}


# ================================================== T6-03 provider id received, database write fails
def test_t6_03_success_received_but_not_persisted_recovers_by_reads_only(world, session_for, sim, ps, db, monkeypatch):
    _d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    pf.die_at(monkeypatch, "worker.after_send")         # the response arrived; the process dies before recording
    ps.tick()
    assert ps.counts()["committed"] == 1 and pf.intent(db, pid).status == "SENDING"
    ps.rig.advance(seconds=31)
    ps.rig.watchdog()
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=4, step=timedelta(seconds=31)) == "PUBLISHED"
    assert ps.counts()["publish_requests"] == 1
    assert pf.intent(db, pid).status == "CONFIRMED"


# ===================================================== T6-04 5xx / malformed after the publish request
@pytest.mark.parametrize(("mode", "committed"), [("commit_then_500", 1), ("commit_then_malformed", 1),
                                                 ("outage", 0)])
def test_t6_04_ambiguous_publish_answers_are_unknown_never_retried(world, session_for, sim, ps, db, mode, committed):
    d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    ps.faults({"op": "publish", "mode": mode, "times": 1})
    assert ps.until(db, pid, {"UNKNOWN_PUBLISH"}, rounds=6) == "UNKNOWN_PUBLISH"
    assert _publish_action(db, pid).status == "SUCCEEDED"            # the send happened; never re-armed
    assert "retry" not in dfw.get(d, pid)["dispatch"]["allowed"]
    _reads(ps, db, pid, 7)
    end = dfw.post(db, pid).status
    assert end == ("PUBLISHED" if committed else "UNKNOWN_PUBLISH")
    assert ps.counts()["publish_requests"] == 1 and ps.counts()["committed"] == committed


# =============================================================== T6-05 / T6-20 quota coordination
def test_t6_05_last_quota_slot_one_local_reservation_wins(world, session_for, sim, ps, db, monkeypatch):
    d = dfw.destination(world, session_for, sim)
    a = pf.schedule(d, "FEED_IMAGE", [d.asset], caption="a")["id"]
    b = pf.schedule(d, "FEED_IMAGE", [d.asset], caption="b")["id"]
    ps.quota(dfw.post(db, a).target_account_id, total=1)
    ps.rig.set(DUE - timedelta(seconds=100))
    ps.ready(db, a)
    ps.ready(db, b)
    ps.rig.set(DUE)
    ps.tick()                                              # both handoffs
    pf.die_at(monkeypatch, "worker.after_intent")        # the winner holds its reservation (COMMITTED), nothing sent
    ps.tick()
    holder = a if pf.intent(db, a) else b
    other = b if holder == a else a
    assert pf.intent(db, holder).status == "COMMITTED"
    ps.tick(2)
    assert pf.intent(db, other) is None
    o = dfw.post(db, other)
    assert o.status == "AWAITING_PUBLISHER" and o.publish_reason == "quota_exhausted", (o.status, o.publish_reason)
    assert [r.status for r in pf.reservations(db)] == ["HELD"]
    assert ps.counts()["publish_requests"] == 0
    view = dfw.get(d, other)["dispatch"]
    assert view["publish_reason"] == "quota_exhausted" and "quota" in view["label"].lower()


def test_t6_20_uncertain_reservations_are_not_released_and_external_usage_counts(world, session_for, sim, ps, db):
    d = dfw.destination(world, session_for, sim)
    a = pf.schedule(d, "FEED_IMAGE", [d.asset], caption="a")["id"]
    b = pf.schedule(d, "FEED_IMAGE", [d.asset], caption="b")["id"]
    account = dfw.post(db, a).target_account_id
    ps.quota(account, total=3, external_usage=1)          # another publisher already used one slot
    ps.rig.set(DUE - timedelta(seconds=100))
    ps.ready(db, a)
    ps.ready(db, b)
    ps.rig.set(DUE)
    ps.tick()                                              # both handoffs
    ps.faults({"op": "publish", "mode": "commit_then_drop", "times": 1})
    ps.tick()                                              # both publish attempts, one round
    holder = a if pf.intent(db, a) else b
    other = b if holder == a else a
    assert dfw.post(db, holder).status == "UNKNOWN_PUBLISH"
    assert [r.status for r in pf.reservations(db)] == ["UNCERTAIN"]
    # provider says usage 2 (external 1 + the uncertain one, which did commit); the local UNCERTAIN
    # reservation still counts: 3 - 2 - 1 = 0, so the other waits (conservative double count, never oversubscribed)
    o = dfw.post(db, other)
    assert o.status == "AWAITING_PUBLISHER" and o.publish_reason == "quota_exhausted", (o.status, o.publish_reason)
    assert pf.intent(db, other) is None and ps.counts()["publish_requests"] == 1
    # the uncertain one is resolved by reads (CONSUMED, never released); the other goes once quota allows
    ps.quota(account, total=4, external_usage=1)
    assert ps.until(db, holder, {"PUBLISHED"}, rounds=4, step=timedelta(seconds=31)) == "PUBLISHED"
    assert next(r.status for r in pf.reservations(db)) == "CONSUMED"
    assert ps.until(db, other, {"PUBLISHED"}, rounds=6, step=timedelta(seconds=31)) == "PUBLISHED"
    assert ps.counts()["publish_requests"] == 2 and ps.counts()["committed"] == 2


# ======================================================================= T6-06 quota endpoint problems
@pytest.mark.parametrize("mode", ["outage", "shape_changed"])
def test_t6_06_quota_unavailable_or_changed_defers_visibly(world, session_for, sim, ps, db, mode):
    d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    ps.faults({"op": "quota", "mode": mode, "times": 0})
    ps.tick(3)
    post = dfw.post(db, pid)
    reason = "quota_unavailable" if mode == "outage" else "quota_shape_changed"
    assert post.status == "AWAITING_PUBLISHER" and post.publish_reason == reason
    assert pf.intent(db, pid) is None and ps.counts()["publish_requests"] == 0
    assert dfw.get(d, pid)["dispatch"]["publish_reason"] == reason
    ps.faults()
    ps.rig.advance(seconds=31)
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=6) == "PUBLISHED"


# =========================================================== T6-07 / T6-19 carousel child failures
def _carousel(world, session_for, sim, n=3):
    d = dfw.destination(world, session_for, sim)
    kids = [pf.image_asset(d, "CAROUSEL", i) for i in range(n)]
    return d, pf.schedule(d, "CAROUSEL", kids, caption="carousel")["id"]


def test_t6_07_child_two_fails_nothing_partial_order_restored(world, session_for, sim, ps, db):
    _d, pid = _carousel(world, session_for, sim)
    ps.faults({"op": "create", "mode": "error_status", "nth": 2, "times": 1})
    pf.to_due(ps, db, pid)
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=8) == "PUBLISHED"
    conts = pf.containers(db, pid)
    assert [(c.ordinal, c.build, c.status) for c in conts] == [
        (0, 1, "PUBLISHED"), (1, 1, "FINISHED"), (2, 1, "ERROR"), (2, 2, "FINISHED"), (3, 1, "FINISHED")]
    valid = [c.provider_container_id[4:] for c in conts if c.ordinal > 0 and c.status == "FINISHED"]
    (parent,) = [e for e in ps.log("create") if e.get("media_type") == "CAROUSEL"]
    assert parent["children"] == ",".join(valid)
    (publication,) = ps.ledger()["publications"]
    assert publication["container"] == conts[0].provider_container_id[4:] and ps.counts()["containers"] == 5


def test_t6_19_lost_create_response_rebuilds_with_visible_orphan(world, session_for, sim, ps, db):
    _d, pid = _carousel(world, session_for, sim)
    ps.faults({"op": "create", "mode": "drop_response", "nth": 1, "times": 1})
    pf.to_due(ps, db, pid)
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=8) == "PUBLISHED"
    conts = pf.containers(db, pid)
    assert [(c.ordinal, c.build, c.status) for c in conts if c.ordinal == 1] == [(1, 1, "CREATE_UNKNOWN"), (1, 2, "FINISHED")]
    led = ps.ledger()
    assert led["counters"]["containers_created"] == 5                     # the orphan is visible in the ledger
    orphan = set(led["containers"]) - {c.provider_container_id[4:] for c in conts if c.provider_container_id}
    assert len(orphan) == 1 and led["containers"][orphan.pop()]["publications"] == []
    assert ps.counts()["publish_requests"] == 1


# ======================================================================= T6-08 parent still processing
def test_t6_08_parent_processing_waits_children_never_published(world, session_for, sim, ps, db):
    import time
    _d, pid = _carousel(world, session_for, sim, n=2)
    ps.faults({"op": "create", "mode": "delay:3", "nth": 3, "times": 1})   # the parent (3rd create)
    ps.rig.set(DUE - timedelta(seconds=100))
    for _ in range(6):
        ps.tick()
        ps.rig.advance(seconds=6)
    assert any(c.ordinal == 0 and c.status == "IN_PROGRESS" for c in pf.containers(db, pid))
    ps.rig.set(DUE)
    ps.tick(3)
    assert ps.counts()["publish_requests"] == 0 and dfw.post(db, pid).status == "AWAITING_PUBLISHER"
    time.sleep(3.2)
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=8, step=timedelta(seconds=6)) == "PUBLISHED"
    assert {p["container"] for p in ps.ledger()["publications"]} == {pf.containers(db, pid)[0].provider_container_id[4:]}


# =============================================================== T6-09 expiry before vs after intent
def test_t6_09_expired_before_intent_rebuilds_after_uncertain_send_only_reconciles(world, session_for, sim, ps, db):
    _d, pid, p2 = _two(world, session_for, sim, DUE + timedelta(minutes=10))
    pf.to_due(ps, db, pid)
    ps.faults({"op": "status", "mode": "expire", "times": 1})          # the final pre-flight read expires it
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=10) == "PUBLISHED"
    assert [(c.build, c.status) for c in pf.containers(db, pid)] == [(1, "EXPIRED"), (2, "PUBLISHED")]
    # second post: the send is uncertain (503, nothing committed), then the container expires: reads only
    pf.to_due(ps, db, p2, due=DUE + timedelta(minutes=10))
    ps.faults({"op": "publish", "mode": "outage", "times": 1})
    assert ps.until(db, p2, {"UNKNOWN_PUBLISH"}, rounds=6) == "UNKNOWN_PUBLISH"
    ps.faults({"op": "status", "mode": "expire", "times": 1})
    _reads(ps, db, p2, 7)
    assert dfw.post(db, p2).status == "UNKNOWN_PUBLISH"
    assert [(c.build, c.status) for c in pf.containers(db, p2)] == [(1, "FINISHED")]     # never rebuilt
    assert "read_expired" in {e.outcome for e in pf.evidence(db, p2)}
    assert ps.counts()["publish_requests"] == 2 and ps.counts()["committed"] == 1


# ==================================================================== T6-10 published, id unavailable
def test_t6_10_published_without_media_id_then_later_recovery(world, session_for, sim, ps, db):
    d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    ps.faults({"op": "publish", "mode": "commit_then_drop", "times": 1},
              {"op": "status", "mode": "hide_media_id", "times": 0})
    ps.until(db, pid, {"UNKNOWN_PUBLISH"}, rounds=6)
    assert ps.until(db, pid, {"PUBLISHED_ID_PENDING"}, rounds=4, step=timedelta(seconds=31)) == "PUBLISHED_ID_PENDING"
    post = dfw.post(db, pid)
    assert post.provider_media_id is None and post.publish_confirmed_at is not None and post.published_at is None
    view = dfw.get(d, pid)["dispatch"]
    assert view["label"].startswith("Confirmed published in simulation · ID unavailable") and view["can_reconcile"]
    assert pf.intent(db, pid).status == "CONFIRMED_ID_PENDING"
    _reads(ps, db, pid, 6)                                              # budget spent, no id, still no fiction
    assert dfw.post(db, pid).status == "PUBLISHED_ID_PENDING"
    ps.faults()
    assert _reconcile(d, pid).status_code == 200                      # operator: more READS, nothing else
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=3, step=timedelta(seconds=31)) == "PUBLISHED"
    assert dfw.post(db, pid).provider_media_id == "sim:" + ps.ledger()["publications"][0]["media_id"]
    assert ps.counts()["publish_requests"] == 1


# ========================================================================= T6-11 cancellation races
def test_t6_11_cancel_before_intent_wins_after_intent_is_refused(world, session_for, sim, ps, db, monkeypatch):
    d, pid, p2 = _two(world, session_for, sim, DUE + timedelta(minutes=10))
    pf.to_due(ps, db, pid)
    ps.rig.sweep()
    ps.rig.relay()                                       # the PUBLISH message is in flight
    r = dfw.transition(d, pid, "cancel")
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    assert ps.deliver() == ["ignored"] and ps.counts()["publish_requests"] == 0
    pf.to_due(ps, db, p2, due=DUE + timedelta(minutes=10))
    late = {}
    pf.die_at(monkeypatch, "worker.after_intent", then=lambda: late.update(r=dfw.transition(d, p2, "cancel")))
    ps.tick()
    assert late["r"].status_code == 409
    err = late["r"].json()["error"]
    assert err["code"] == "publish_in_flight" and err["details"]["intent_committed_at"] in err["message"]
    assert ps.until(db, p2, {"PUBLISHED"}, rounds=3) == "PUBLISHED"
    assert ps.counts()["publish_requests"] == 1


# ======================================================== T6-12 bounded waits, rate limits, unknown status
def test_t6_12_bounded_polling_backoff_and_unknown_status(world, session_for, sim, ps, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "publish_max_polls", 3)
    _d, pid = _image(world, session_for, sim)
    ps.faults({"op": "create", "mode": "delay:3600", "times": 1},
              {"op": "status", "mode": "rate_limit", "nth": 2, "times": 1},
              {"op": "status", "mode": "unknown_status", "nth": 3, "times": 1})
    ps.rig.set(DUE - timedelta(seconds=100))
    for _ in range(12):
        ps.tick()
        ps.rig.advance(seconds=6)
    post = dfw.post(db, pid)
    assert post.status == "NEEDS_REVIEW" and post.publish_reason == "container_processing_timeout"
    polls = pf.provider_actions(db, pid, "POLL_CONTAINER")
    assert [a.work_key for a in polls] == ["c0.b1.p1", "c0.b1.p2", "c0.b1.p3"]
    assert any(a.attempts == 2 for a in polls), [(a.work_key, a.attempts, a.status, a.last_error_code) for a in polls]
    assert ps.counts()["status_reads"] <= 5 and ps.counts()["publish_requests"] == 0


# ====================================================== T6-14 disabled modes and refusals (no publish path)
def test_t6_14_flag_off_keeps_phase5_and_nothing_can_publish(world, session_for, sim, ps, db, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "publish_simulation_enabled", False)
    _d, pid = _image(world, session_for, sim)
    ps.rig.set(DUE - timedelta(seconds=100))
    ps.tick(3)
    ps.rig.set(DUE)
    ps.tick(3)
    post = dfw.post(db, pid)
    assert post.status == "AWAITING_PUBLISHER" and post.publish_mode is None and post.publish_next_at is None
    assert ps.counts() == {k: 0 for k in ps.counts()}
    with pytest.raises(pub.PublishDisabled, match="publish_simulation_disabled"):
        pub.get_client()
    for k, v, why in (("instagram_provider_mode", "disabled", "provider_disabled"),     # dispatch's own gate first
                      ("live_publishing_enabled", True, "live_publishing_refused"),
                      ("storage_backend", "r2", "storage_backend_unsupported"),
                      ("media_internal_base_url", "", "media_internal_origin_missing"),
                      ("media_internal_base_url", "http://api:8000/x", "media_internal_origin_invalid")):
        monkeypatch.setattr(s, "publish_simulation_enabled", True)
        with monkeypatch.context() as m:
            m.setattr(s, k, v)
            assert s.publish_config_problem() == why
    from pydantic import ValidationError

    from flipos_instagram.settings import Settings
    with pytest.raises(ValidationError):
        Settings(APP_ENV="production", PUBLISH_SIMULATION_ENABLED="true", SESSION_SECRET="x" * 40,
                 DATABASE_URL="postgresql+psycopg://u:p@h/d")
    with pytest.raises(pub.PublishDisabled):
        pub.provisional_live_client(httpx.HTTPTransport())              # never a socket-capable live client


# =================================================================== T6-15 / T6-31 leases and fences
def test_t6_15_two_workers_race_the_final_intent_one_send(world, session_for, sim, ps, db):
    _d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    ps.rig.sweep()
    ps.rig.relay()
    post = dfw.post(db, pid)
    assert len(ps.rig.sent) == 1, (post.status, post.publish_stage, post.publish_next_at, post.publish_reason,
                                   [(a.step, a.work_key, a.status) for a in dfw.actions(db, pid)])
    ((p1, _),) = ps.rig.sent
    ps.rig.sent = []
    with ps.rig.factory() as s:
        old = worker.claim(s, p1, "worker:old")                       # claimed, then stalls (no work)
    ps.rig.advance(seconds=31)
    ps.rig.watchdog()                                                    # pre-intent: re-armed, new sequence
    for _ in range(10):                                                  # its retry backoff, then requeued
        ps.rig.sweep()
        ps.rig.relay()
        if ps.rig.sent:
            break
        ps.rig.advance(seconds=5)
    ((p2, _),) = ps.rig.sent
    ps.rig.sent = []
    assert p2["seq"] == p1["seq"] + 1
    with ps.rig.factory() as s:
        new = worker.claim(s, p2, "worker:new")
    assert new.fence == old.fence + 1
    assert publisher.run(ps.rig.factory, old, "worker:old") == "fenced_out"   # its intent can never commit
    assert ps.counts()["publish_requests"] == 0 and pf.intent(db, pid) is None
    assert publisher.run(ps.rig.factory, new, "worker:new") == "published"
    assert publisher.run(ps.rig.factory, old, "worker:old") == "fenced_out"
    assert worker.handle(ps.rig.factory, p1, "w") == "ignored" and worker.handle(ps.rig.factory, p2, "w") == "ignored"
    assert ps.counts()["publish_requests"] == 1 and pf.intent(db, pid).fence == new.fence


def test_t6_16_paused_sender_loses_authority_reads_only_afterwards(world, session_for, sim, ps, db, monkeypatch):
    _d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)

    def stall():                       # the sender is paused right after its intent committed
        ps.rig.advance(seconds=31)
        assert ps.rig.watchdog().senders_lost == 1
        ps.tick(2)                     # another worker observes UNKNOWN_PUBLISH: reads only (none for unsent)
    pf.die_at(monkeypatch, "worker.after_intent", then=stall)
    out = ps.tick()
    assert any(o.startswith("withheld:send_authority_lost") for o in out), out
    assert ps.counts()["publish_requests"] == 0 and pf.intent(db, pid).status == "ABANDONED"
    assert dfw.post(db, pid).status == "UNKNOWN_PUBLISH"


def test_t6_16_sender_paused_after_send_authority_cannot_be_recalled(world, session_for, sim, ps, db, monkeypatch):
    """Documented residual: once SENDING is committed, a resumed sender may still send its ONE request.
    Fencing cannot recall it; the outcome is recorded against the same intent, no second permit exists."""
    _d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)

    def stall():
        ps.rig.advance(seconds=31)
        ps.rig.watchdog()
        assert pf.intent(db, pid).status == "UNCERTAIN"
        ps.tick(2)                     # a second worker reads the exact container: not yet published
    pf.die_at(monkeypatch, "worker.before_send", then=stall)
    ps.tick()
    assert ps.counts()["publish_requests"] == 1
    assert dfw.post(db, pid).status == "PUBLISHED" and pf.intent(db, pid).status == "CONFIRMED"
    assert len(pf.provider_actions(db, pid, "PUBLISH")) == 1


def test_t6_31_watchdog_never_returns_uncertainty_and_deadline_applies_pre_intent(world, session_for, sim, ps, db,
                                                                                   monkeypatch):
    _d, pid, p2 = _two(world, session_for, sim, DUE + timedelta(hours=1))
    pf.to_due(ps, db, pid)
    pf.die_at(monkeypatch, "worker.before_send")
    ps.tick()
    for _ in range(3):
        ps.rig.advance(seconds=600)
        ps.rig.watchdog()
        ps.tick()
    assert dfw.post(db, pid).status == "UNKNOWN_PUBLISH"                # never back to PREPARE/QUEUED/MISSED
    assert not [a for a in dfw.actions(db, pid) if a.step == "PREPARE" and a.status in ("QUEUED", "CLAIMED")]
    # an authorized AWAITING_PUBLISHER post past due + grace (quota never available) becomes MISSED
    pf.to_due(ps, db, p2, due=DUE + timedelta(hours=1))
    ps.faults({"op": "quota", "mode": "outage", "times": 0})
    ps.tick(2)
    ps.rig.set(DUE + timedelta(hours=1) + GRACE + timedelta(seconds=1))
    ps.tick(2)
    assert dfw.post(db, p2).status == "MISSED" and ps.counts()["publish_requests"] == 0


# ================================================== T6-17 changes during preparation and after intent
def test_t6_17_revision_change_pause_and_cross_client(world, session_for, sim, ps, db, monkeypatch):
    # preparation starts 10 minutes ahead, so a revision change during it is still a valid schedule (>= 5 min)
    monkeypatch.setattr(get_settings(), "dispatch_prepare_lead_image", 600)
    d, pid, p2 = _two(world, session_for, sim, DUE + timedelta(minutes=20), caption="first")
    ps.rig.set(DUE - timedelta(minutes=9))
    ps.ready(db, pid)
    old = [c.provider_container_id for c in pf.containers(db, pid)]
    r = dfw.edit(d, pid, "second")
    assert r.status_code == 200, r.text                               # new revision + generation: back to PENDING
    ps.tick()
    assert dfw.post(db, pid).status != "PUBLISHED"
    ps.ready(db, pid)
    ps.rig.set(DUE)
    assert ps.until(db, pid, {"PUBLISHED"}, rounds=8) == "PUBLISHED"
    (publication,) = ps.ledger()["publications"]
    assert "sim:" + publication["container"] not in old
    assert ps.log("create")[-1]["caption_sha256"] == hashlib.sha256(b"second").hexdigest()
    # pause committed between intent and send: the send is withheld (provably unsent)
    pf.to_due(ps, db, p2, due=DUE + timedelta(minutes=20))
    pause = lambda: d.s.client.post(f"/api/clients/{d.cid}/dispatch/pause", headers=d.s.h(),  # noqa: E731
                                     json={"scope": "client", "reason": "incident"})
    pf.die_at(monkeypatch, "worker.after_intent", then=lambda: pause())
    out = ps.tick()
    assert any(o.startswith("withheld:paused_client") for o in out), out
    assert pf.intent(db, p2).status == "WITHHELD" and dfw.post(db, p2).publish_stage == "withheld_unsent"
    assert ps.counts()["publish_requests"] == 1
    # cross-client: another client's operator sees nothing and can request nothing
    sb, cb, _ = schedflow.connect(
        world, session_for, sim, who="carol", client="b", username="acme_newhandle_sim", person="morgan")
    r = sb.client.post(f"/api/clients/{cb}/drafts/{p2}/reconcile", headers=sb.h(), json={"expected_version": 1})
    assert r.status_code == 404
    assert sb.client.get(f"/api/clients/{cb}/drafts/{p2}").status_code == 404


# ===================================================== T6-18 / T6-32 delivery: digest, expiry, origins
def test_t6_18_delivery_verification_refuses_bad_transfers(world, session_for, sim, ps, db):
    from flipos_instagram.media import delivery
    from flipos_instagram.media import storage as st
    d = dfw.destination(world, session_for, sim)
    cid, aid = uuid.UUID(d.cid), uuid.UUID(d.asset)
    g = delivery.issue_internal(db, st.get_storage(), client_id=cid, asset_id=aid)
    assert g.url.startswith(pf.INTERNAL + "/api/media/delivery/")
    from fastapi.testclient import TestClient

    from flipos_instagram.main import app
    with TestClient(app, base_url=pf.INTERNAL) as http:
        assert delivery.verify_stream(g, http, origin=pf.INTERNAL) == {"bytes": g.byte_size, "sha256_match": True,
                                                                       "range_ok": True}
        body = http.get(g.url).content
    assert hashlib.sha256(body).hexdigest() == g.sha256

    def mock(handler):
        return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    ok = {"content-type": g.content_type}
    cases = {
        "delivery_html_response": lambda r: httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>"),
        "delivery_redirect_unapproved": lambda r: httpx.Response(302, headers={"location": "http://evil/x"}),
        "delivery_bytes_mismatch": lambda r: httpx.Response(200, headers=ok, content=bytes(len(body))),
        "delivery_oversized": lambda r: httpx.Response(200, headers=ok, content=body + b"x"),
        "delivery_truncated": lambda r: httpx.Response(200, headers=ok, content=body[:-1]),
        "delivery_expired": lambda r: httpx.Response(403, headers={"x-flipos-reason": "expired"}),
        "delivery_not_found": lambda r: httpx.Response(404),
        "delivery_wrong_type": lambda r: httpx.Response(200, headers={"content-type": "image/png"}, content=body),
    }
    for code, handler in cases.items():
        with pytest.raises(delivery.DeliveryError) as e, mock(handler) as http:
            delivery.verify_stream(g, http, origin=pf.INTERNAL)
        assert e.value.code == code, code
    with pytest.raises(delivery.DeliveryError) as e, mock(cases["delivery_not_found"]) as http:
        delivery.verify_stream(g, http, origin="http://api-internal:8001")       # changed port
    assert e.value.code == "delivery_origin_unapproved"
    # a tampered asset reference / signature is refused by the real endpoint
    with TestClient(app, base_url=pf.INTERNAL) as http:
        forged = g.url.replace(str(aid), str(uuid.uuid4()))
        assert http.get(forged).status_code in (403, 404)
        assert http.get(g.url.replace("sig=", "sig=0")).status_code == 403


def test_t6_32_simulator_fetches_only_from_the_internal_origin(world, session_for, sim, ps, db, monkeypatch):
    monkeypatch.setenv("SIM_MEDIA_ORIGIN", "http://api-internal:9999")    # the simulator trusts another port
    _d, pid = _image(world, session_for, sim)
    ps.rig.set(DUE - timedelta(seconds=100))
    for _ in range(6):
        ps.tick()
    post = dfw.post(db, pid)
    assert post.status == "NEEDS_REVIEW" and post.publish_reason.startswith("provider_rejected")
    (fetch,) = ps.log("media_fetch")
    assert fetch["ok"] is False and fetch["reason"] == "origin_not_allowed"
    assert "sig" not in str(fetch) and "exp=" not in str(ps.ledger())
    assert ps.counts()["containers"] == 0 and ps.counts()["publish_requests"] == 0


# ================================================================ T6-21 slow processing past the deadline
def test_t6_21_processing_past_deadline_is_missed_never_published(world, session_for, sim, ps, db):
    _d, pid = _image(world, session_for, sim)
    ps.faults({"op": "create", "mode": "delay:3600", "times": 1})
    ps.rig.set(DUE - timedelta(seconds=100))
    ps.tick(3)
    ps.rig.set(DUE + GRACE)
    ps.tick(2)
    assert dfw.post(db, pid).status == "AWAITING_PUBLISHER"
    ps.rig.set(DUE + GRACE + timedelta(seconds=1))
    ps.tick(2)
    post = dfw.post(db, pid)
    assert post.status == "MISSED" and post.publish_next_at is None and ps.counts()["publish_requests"] == 0
    ps.tick(3)
    assert not [a for a in pf.provider_actions(db, pid) if a.status in ("QUEUED", "CLAIMED", "RETRY_WAIT")]


# ===================================================================== T6-23 logs and queue messages
def test_t6_23_logs_and_messages_carry_no_secrets(world, session_for, sim, ps, db, caplog):
    caplog.set_level(logging.DEBUG)
    caption = "secret-caption-" + uuid.uuid4().hex
    _d, pid = _image(world, session_for, sim, caption=caption)
    seen = []
    real = ps.rig.sender
    ps.rig.sender = lambda p, m: (seen.append(dict(p)), real(p, m))[1]
    ps.faults({"op": "publish", "mode": "commit_then_malformed", "times": 1})
    pf.to_due(ps, db, pid)
    ps.until(db, pid, {"PUBLISHED"}, rounds=8, step=timedelta(seconds=31))
    assert seen and all(set(p) == {"v", "action_id", "client_id", "seq", "message_id"} for p in seen)
    tokens = list(sim.state.page_tokens) + list(sim.state.tokens)
    blob = caplog.text + str([e.details for e in pf.evidence(db, pid)])
    for bad in [*tokens, caption, "Bearer ", "<html>"]:
        assert bad not in blob, bad
    assert not re.search(r"(sig|exp|signature|access_token)=(?!\[redacted\])", blob), "unredacted query secret"
    assert "dispatch action=" in caplog.text                              # logs still exist


# ================================================================== T6-26 starvation and isolation
def test_t6_26_a_stuck_account_does_not_starve_another(world, session_for, sim, ps, db):
    import time
    db.execute(update(ClientAccount).where(ClientAccount.id == world.clients["b"].id).values(requires_approval=False))
    db.commit()
    d1, stuck = _image(world, session_for, sim)
    _d2, healthy = _image(world, session_for, sim, who="carol", client="b", username="acme_newhandle_sim",
                         person="morgan")
    ps.rig.set(DUE - timedelta(seconds=100))
    ps.ready(db, stuck)
    ps.ready(db, healthy)
    ps.rig.set(DUE)
    stuck_account = dfw.post(db, stuck).target_account_id.removeprefix("sim:")
    ps.faults({"op": "publish", "mode": "outage", "account": stuck_account, "times": 0})  # its send: unknown
    t0 = time.monotonic()
    ps.until(db, healthy, {"PUBLISHED"}, rounds=6)
    took = time.monotonic() - t0
    assert dfw.post(db, stuck).status == "UNKNOWN_PUBLISH"                     # held, reads only
    assert dfw.edit(d1, dfw.schedule_at(d1, DUE + timedelta(days=1), caption="x")["id"], "y").status_code == 200
    assert took < 30, f"healthy account took {took:.1f}s of local time to simulated confirmation (n=1)"


# ======================================================= T6-27 flag off, then on: history never sent
def test_t6_27_historical_handoffs_are_never_sent_new_schedules_advance(world, session_for, sim, ps, db,
                                                                         monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "publish_simulation_enabled", False)
    d, old = _image(world, session_for, sim)
    # scheduled now, prepared only after the flag is on (its lead starts at DUE + 8 min)
    new = pf.schedule(d, "FEED_IMAGE", [d.asset], caption="new", due=DUE + timedelta(minutes=10))["id"]
    ps.rig.set(DUE - timedelta(seconds=100))
    ps.tick(3)
    ps.rig.set(DUE)
    ps.tick(3)
    assert dfw.post(db, old).status == "AWAITING_PUBLISHER"
    monkeypatch.setattr(s, "publish_simulation_enabled", True)                    # the flag is switched on
    pf.to_due(ps, db, new, due=DUE + timedelta(minutes=10))
    ps.rig.sent = []                                    # the handoff's own messages are lost (broker restart)
    ps.rig.watchdog()
    assert ps.until(db, new, {"PUBLISHED"}, rounds=8, step=timedelta(seconds=31)) == "PUBLISHED"
    ps.rig.set(DUE + GRACE * 3)
    ps.tick(3)
    o = dfw.post(db, old)
    assert o.status == "AWAITING_PUBLISHER" and o.publish_mode is None             # untouched, never MISSED
    assert ps.counts()["publish_requests"] == 1 and len(pf.provider_actions(db, new, "PUBLISH")) == 1


# =============================================== T6-28 durable work identities, fail-closed steps
def test_t6_28_work_identity_constraints_and_redelivery(world, session_for, sim, ps, db):
    _d, pid = _carousel(world, session_for, sim)
    pf.to_due(ps, db, pid)
    ps.until(db, pid, {"PUBLISHED"}, rounds=8)
    acts = pf.provider_actions(db, pid)
    keys = [(a.step, a.work_key) for a in acts]
    assert len(keys) == len(set(keys)) and ("CREATE_CONTAINER", "c2.b1") in keys and ("PUBLISH", "p1") in keys
    before = ps.counts()
    for a in acts:                                                     # every old message again: no effect
        assert worker.handle(ps.rig.factory, pf.payload(a), "worker:dup") == "ignored"
    assert ps.counts() == before
    a = acts[0]
    with pytest.raises(IntegrityError), db.begin_nested():                                # unknown step / bad key refused by the DB
        db.execute(text("UPDATE dispatch_actions SET step = 'TELEPORT' WHERE id = :i"), {"i": a.id})
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(text("UPDATE dispatch_actions SET work_key = 'C1 B1' WHERE id = :i"), {"i": a.id})
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(text("UPDATE dispatch_actions SET work_key = '' WHERE id = :i"), {"i": a.id})
    with pytest.raises(DBAPIError), db.begin_nested():
        db.execute(text("UPDATE dispatch_executions SET fence = 99 WHERE post_id = :p"), {"p": pid})
    with pytest.raises(DBAPIError), db.begin_nested():
        db.execute(text("UPDATE publish_evidence SET outcome = 'x' WHERE post_id = :p"), {"p": pid})
    db.rollback()
    # a RECONCILE message for a post that is not held is closed without any read
    row = DispatchAction(client_id=a.client_id, post_id=a.post_id, revision_no=a.revision_no,
                         schedule_generation=a.schedule_generation, connection_generation=a.connection_generation,
                         step="RECONCILE", work_key="r9", status="QUEUED", delivery_seq=1, deliveries=1,
                         due_at=a.due_at, eligible_at=a.due_at)
    db.add(row)
    db.commit()
    reads = ps.counts()["status_reads"]
    assert worker.handle(ps.rig.factory, pf.payload(row), "w") == "ignored"
    db.expire_all()
    assert db.get(DispatchAction, row.id).status == "SUPERSEDED" and ps.counts()["status_reads"] == reads


# ========================================= T6-29 the generic transition API cannot assert an outcome
def test_t6_29_no_route_asserts_success_or_reopens_a_send(world, session_for, sim, ps, db):
    d, pid = _image(world, session_for, sim)
    pf.to_due(ps, db, pid)
    ps.faults({"op": "publish", "mode": "commit_then_drop", "times": 1})
    ps.until(db, pid, {"UNKNOWN_PUBLISH"}, rounds=6)
    for action in ("reconcile_published", "reconcile_failed", "reconcile_inconclusive", "publish_succeeded",
                   "resolve_to_draft", "resolve_to_pending", "approve", "schedule", "request_approval", "cancel",
                   "resume_after_reconnect", "reschedule", "unschedule", "withdraw", "reject"):
        r = dfw.transition(d, pid, action)
        assert r.status_code in (403, 409, 422), (action, r.status_code)
        assert dfw.post(db, pid).status == "UNKNOWN_PUBLISH"
    assert dfw.reschedule(d, pid, DUE + timedelta(days=1)).status_code == 409
    assert dfw.edit(d, pid, "again").status_code == 409
    with pytest.raises(DBAPIError):                                    # even a raw write cannot reopen it
        db.execute(update(ScheduledPost).where(ScheduledPost.id == uuid.UUID(pid)).values(status="PENDING"))
    db.rollback()
    assert ps.counts()["publish_requests"] == 1
    # the reconcile route needs post.reconcile (admin): an editor is refused
    v = dfw.get(d, pid)["version"]
    for who in ("bob", "dave"):                                       # editor, viewer
        s = session_for(world.email(who), world.password)
        r = s.client.post(f"/api/clients/{d.cid}/drafts/{pid}/reconcile", headers=s.h(), json={"expected_version": v})
        assert r.status_code == 403, (who, r.status_code)
    assert dfw.post(db, pid).status == "UNKNOWN_PUBLISH" and ps.counts()["publish_requests"] == 1


# ========================================= T6-30 evidence constraints in real PostgreSQL
def test_t6_30_published_evidence_and_media_identity_constraints(world, session_for, sim, ps, db):
    _d, pid, p2 = _two(world, session_for, sim, DUE + timedelta(minutes=10))
    pf.to_due(ps, db, pid)
    ps.until(db, pid, {"PUBLISHED"}, rounds=6)
    post = dfw.post(db, pid)
    pid2 = uuid.UUID(p2)
    with pytest.raises(DBAPIError), db.begin_nested():                                    # PUBLISHED needs evidence + barrier
        db.execute(update(ScheduledPost).where(ScheduledPost.id == pid2).values(
            status="PUBLISHED", provider_media_id="sim:1", published_at=post.published_at))
    with pytest.raises(DBAPIError), db.begin_nested():                                    # no confirmation without an intent
        db.execute(update(ScheduledPost).where(ScheduledPost.id == pid2).values(
            status="PUBLISHED_ID_PENDING", publish_barrier_at=post.published_at))
    with pytest.raises(DBAPIError), db.begin_nested():                                    # a known media id never changes
        db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id).values(provider_media_id="sim:2"))
    with pytest.raises(DBAPIError), db.begin_nested():                                    # evidence must be authoritative + own
        other = db.execute(select(PublishEvidence.id).where(PublishEvidence.authoritative.is_(False))
                           .limit(1)).scalar_one()
        db.execute(update(ScheduledPost).where(ScheduledPost.id == post.id).values(publish_evidence_id=other))
    with pytest.raises(DBAPIError), db.begin_nested():                                    # intents: no way back, no delete
        db.execute(text("UPDATE publish_intents SET status = 'SENDING' WHERE post_id = :p"), {"p": post.id})
    with pytest.raises(DBAPIError), db.begin_nested():
        db.execute(text("DELETE FROM publish_intents WHERE post_id = :p"), {"p": post.id})
    with pytest.raises(DBAPIError), db.begin_nested():
        db.execute(text("DELETE FROM scheduled_posts WHERE id = :p"), {"p": post.id})
    db.rollback()
    # the same media id can never be recorded twice for one destination (provider env + account)
    dup = db.execute(text("SELECT count(*) FROM pg_indexes WHERE indexname = 'uq_scheduled_posts_media_per_destination'"))
    assert dup.scalar_one() == 1


# ===================================================================== T6-33 the provisional real contract
def test_t6_33_real_shaped_contract_under_mock_transport_only():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        assert req.url.host == "graph.facebook.com" and req.url.path.startswith("/v27.0/")
        assert "idempotency" not in {k.lower() for k in req.headers} and "access_token" not in str(req.url)
        if req.url.path.endswith("/media_publish"):
            return httpx.Response(502)
        if req.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "1790000000001"})
        if req.url.path.endswith("/content_publishing_limit"):
            return httpx.Response(200, json={"data": [{"quota_usage": 3, "config": {"quota_total": 50,
                                                                                    "quota_duration": 86400}}]})
        return httpx.Response(200, json={"status_code": "PUBLISHED", "id": "1790000000001",
                                         "sim_media_id": "999"})
    c = pub.provisional_live_client(httpx.MockTransport(handler))
    spec = pub.CreateSpec("REELS", media_url="https://media.example/v.mp4", caption="c")
    assert c.create_container(token="T", account_id="1784", spec=spec) == "1790000000001"
    assert calls[-1].headers["authorization"] == "Bearer T"
    assert sorted(httpx.QueryParams(calls[-1].content.decode())) == ["caption", "media_type", "video_url"]
    st = c.container_status(token="T", container_id="1790000000001")
    assert st.status == "PUBLISHED" and st.media_id is None                # no simulator extras on the real shape
    assert "sim_media_id" not in str(calls[-1].url)
    n = len(calls)
    with pytest.raises(pub.PublishError) as e:
        c.publish(token="T", account_id="1784", container_id="1790000000001")
    assert e.value.sent == "maybe" and len(calls) == n + 1                 # exactly one request, no retry
    assert c.quota(token="T", account_id="1784") == pub.Quota(3, 50, 86400)
    mapped = {k: pub.wire_params(pub.CreateSpec(k, media_url="u", caption="c"), ("1", "2"))
              for k in ("IMAGE", "REELS", "STORIES", "CAROUSEL_IMAGE", "CAROUSEL")}
    assert len({tuple(sorted(v.items())) for v in mapped.values()}) == len(mapped)   # distinct mappings
    assert "caption" not in mapped["STORIES"] and "caption" not in mapped["CAROUSEL_IMAGE"]
    with pytest.raises(pub.PublishError):                                   # an id from another namespace
        c.container_status(token="T", container_id="sim:1790000000001")
    sim_client = pub.simulated_client("http://meta-sim:8020", get_settings(), transport=httpx.MockTransport(handler))
    with pytest.raises(pub.PublishError) as e:
        sim_client.container_status(token="T", container_id="1790000000001")     # live id into the simulator
    assert e.value.code == "foreign_id_namespace"
