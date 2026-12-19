import threading
import uuid

from sqlalchemy import select

from flipos_instagram.db import get_sessionmaker
from flipos_instagram.models import IdempotencyReceipt, PublishAuditLog, ScheduledPost


def _cid(world, k="a"):
    return str(world.clients[k].id)


def test_create_list_read_update_draft(world, session_for):
    s = session_for(world.email("bob"), world.password)  # editor
    cid = _cid(world)
    r = s.create_draft(cid, "first caption")
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["status"] == "DRAFT" and d["revision"] == 1 and d["caption"] == "first caption"
    assert d["target_connection_id"] is None and d["scheduled_at"] is None  # nothing scheduled
    assert d["allowed_actions"] == ["request_approval", "schedule", "cancel"]  # editor, no approval policy

    assert s.client.get(f"/api/clients/{cid}/drafts").json()["items"][0]["id"] == d["id"]
    assert s.client.get(f"/api/clients/{cid}/drafts/{d['id']}").json()["caption"] == "first caption"

    u = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}",
                       json={"caption": "second", "expected_revision": 1}, headers=s.h())
    assert u.status_code == 200 and u.json()["revision"] == 2 and u.json()["caption"] == "second"
    with get_sessionmaker()() as chk:
        events = [e.event_type for e in chk.scalars(select(PublishAuditLog).order_by(PublishAuditLog.id))]
    assert events == ["post.created", "post.revised"]


def test_draft_survives_new_process_state_and_new_login(world, session_for):
    # T1-02 (API half): a brand-new client + brand-new session sees the same draft. The compose-level
    # restart is exercised separately and recorded in docs/instagram/progress.md.
    s1 = session_for(world.email("bob"), world.password)
    d = s1.create_draft(_cid(world), "persist me").json()
    get_sessionmaker.cache_clear()  # drop pooled connections/state
    from flipos_instagram.db import get_engine
    get_engine().dispose()
    s2 = session_for(world.email("bob"), world.password)
    got = s2.client.get(f"/api/clients/{_cid(world)}/drafts/{d['id']}").json()
    assert got["id"] == d["id"] and got["caption"] == "persist me" and got["status"] == "DRAFT"
    with get_sessionmaker()() as db:
        assert db.scalar(select(ScheduledPost.scheduled_at).where(ScheduledPost.id == uuid.UUID(d["id"]))) is None


def test_idempotency_key_required_on_create(world, session_for):
    s = session_for(world.email("bob"), world.password)
    r = s.client.post(f"/api/clients/{_cid(world)}/drafts", json={"caption": "x"}, headers=s.h())
    assert r.status_code == 400 and r.json()["error"]["code"] == "idempotency_key_required"


def test_replay_returns_same_resource(world, session_for):
    s = session_for(world.email("bob"), world.password)
    a = s.create_draft(_cid(world), "same", key="replay-1")
    b = s.create_draft(_cid(world), "same", key="replay-1")
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert b.headers["idempotent-replayed"] == "true" and "idempotent-replayed" not in a.headers
    assert len(s.client.get(f"/api/clients/{_cid(world)}/drafts").json()["items"]) == 1


def test_concurrent_identical_creates_share_one_effect(world, session_for, db):
    # T1-07
    sessions = [session_for(world.email("bob"), world.password) for _ in range(6)]
    barrier, results = threading.Barrier(len(sessions)), []

    def go(s):
        barrier.wait()
        results.append(s.create_draft(_cid(world), "race", key="race-key"))

    ts = [threading.Thread(target=go, args=(s,)) for s in sessions]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(r.status_code for r in results) == [201] * len(sessions)
    assert len({r.json()["id"] for r in results}) == 1
    assert sum(1 for r in results if "idempotent-replayed" in r.headers) == len(sessions) - 1
    assert len(db.scalars(select(ScheduledPost)).all()) == 1
    assert len(db.scalars(select(IdempotencyReceipt)).all()) == 1


def test_same_key_different_payload_is_409_and_original_preserved(world, session_for, db):
    # T1-08
    s = session_for(world.email("bob"), world.password)
    first = s.create_draft(_cid(world), "original", key="reuse")
    second = s.create_draft(_cid(world), "edited caption", key="reuse")
    assert second.status_code == 409 and second.json()["error"]["code"] == "idempotency_key_reused"
    got = s.client.get(f"/api/clients/{_cid(world)}/drafts/{first.json()['id']}").json()
    assert got["caption"] == "original" and got["revision"] == 1
    assert len(db.scalars(select(ScheduledPost)).all()) == 1


def test_key_is_scoped_per_tenant_and_operation(world, session_for):
    # the same key text in another tenant is a different scope, not a collision
    a = session_for(world.email("alice"), world.password)
    c = session_for(world.email("carol"), world.password)
    assert a.create_draft(_cid(world, "a"), "x", key="shared").status_code == 201
    assert c.create_draft(_cid(world, "b"), "different", key="shared").status_code == 201


def test_update_idempotency_key_replays_after_success(world, session_for):
    s = session_for(world.email("bob"), world.password)
    d = s.create_draft(_cid(world), "v1").json()
    url = f"/api/clients/{_cid(world)}/drafts/{d['id']}"
    body = {"caption": "v2", "expected_revision": 1}
    a = s.client.patch(url, json=body, headers=s.h("upd-1"))
    b = s.client.patch(url, json=body, headers=s.h("upd-1"))  # would be a stale 409 without the receipt
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert s.client.get(url).json()["revision"] == 2


def test_two_tabs_editing_revision_4(world, session_for):
    # T1-09
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    d = s.create_draft(cid, "r1").json()
    url = f"/api/clients/{cid}/drafts/{d['id']}"
    for rev in (1, 2, 3):
        assert s.client.patch(url, json={"caption": f"r{rev + 1}", "expected_revision": rev}, headers=s.h()).status_code == 200
    tabs = [session_for(world.email("bob"), world.password) for _ in range(2)]
    barrier, out = threading.Barrier(2), {}

    def go(i, t):
        barrier.wait()
        out[i] = t.client.patch(url, json={"caption": f"tab{i}", "expected_revision": 4}, headers=t.h())

    ts = [threading.Thread(target=go, args=(i, t)) for i, t in enumerate(tabs)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    codes = sorted(r.status_code for r in out.values())
    assert codes == [200, 409]
    loser = next(r for r in out.values() if r.status_code == 409)
    assert loser.json()["error"]["code"] == "revision_conflict"
    assert loser.json()["error"]["details"]["current_revision"] == 5
    winner_caption = next(r for r in out.values() if r.status_code == 200).json()["caption"]
    reload = tabs[0].client.get(url).json()
    assert reload["revision"] == 5 and reload["caption"] == winner_caption
    again = tabs[0].client.patch(url, json={"caption": "after reload", "expected_revision": 5}, headers=tabs[0].h())
    assert again.status_code == 200 and again.json()["revision"] == 6


def test_draft_cannot_enter_scheduled_work(world, session_for):
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    d = s.create_draft(cid, "text only").json()
    r = s.client.post(f"/api/clients/{cid}/drafts/{d['id']}/transitions",
                      json={"action": "schedule", "expected_version": d["version"]}, headers=s.h())
    e = r.json()["error"]
    assert r.status_code == 422 and e["code"] == "not_schedulable"
    assert {f["code"] for f in e["fields"]} == {"instagram_identity_required", "media_required",
                                                "schedule_time_required"}
    assert s.client.get(f"/api/clients/{cid}/drafts/{d['id']}").json()["status"] == "DRAFT"


def test_transition_rules_enforced_on_server(world, session_for):
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    d = s.create_draft(cid, "x").json()
    base = f"/api/clients/{cid}/drafts/{d['id']}/transitions"
    unknown = s.client.post(base, json={"action": "enqueue", "expected_version": 1}, headers=s.h())
    assert unknown.status_code == 422  # system-only actions are not reachable over HTTP
    wrong_state = s.client.post(base, json={"action": "unschedule", "expected_version": 1}, headers=s.h())
    assert wrong_state.status_code == 409 and wrong_state.json()["error"]["code"] == "invalid_transition"
    stale = s.client.post(base, json={"action": "cancel", "expected_version": 99}, headers=s.h())
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    ok = s.client.post(base, json={"action": "cancel", "expected_version": 1}, headers=s.h())
    assert ok.status_code == 200 and ok.json()["status"] == "CANCELLED" and ok.json()["allowed_actions"] == []
    # terminal: nothing more, and not editable
    again = s.client.post(base, json={"action": "cancel", "expected_version": 2}, headers=s.h())
    assert again.status_code == 409
    edit = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}",
                          json={"caption": "z", "expected_revision": 1}, headers=s.h())
    assert edit.status_code == 409 and edit.json()["error"]["code"] == "invalid_transition"


def test_client_requiring_approval_blocks_direct_schedule(world, session_for):
    s = session_for(world.email("carol"), world.password)
    cid = _cid(world, "b")
    d = s.create_draft(cid, "x").json()
    r = s.client.post(f"/api/clients/{cid}/drafts/{d['id']}/transitions",
                      json={"action": "schedule", "expected_version": 1}, headers=s.h())
    assert r.status_code == 409 and "requires approval" in r.json()["error"]["message"]
    assert "schedule" not in d["allowed_actions"]  # the UI hint follows the client policy too


def test_allowed_actions_follow_the_callers_role(world, session_for, db):
    from tests.integration.test_tenancy_and_roles import _post_in
    p = _post_in(db, world.clients["a"], status="AWAITING_APPROVAL")
    url = f"/api/clients/{_cid(world)}/drafts/{p.id}"
    bob = session_for(world.email("bob"), world.password)   # editor
    alice = session_for(world.email("alice"), world.password)  # admin
    dave = session_for(world.email("dave"), world.password)  # viewer
    assert bob.client.get(url).json()["allowed_actions"] == ["withdraw", "cancel"]
    assert alice.client.get(url).json()["allowed_actions"] == ["withdraw", "reject", "approve", "cancel"]
    assert dave.client.get(url).json()["allowed_actions"] == []
