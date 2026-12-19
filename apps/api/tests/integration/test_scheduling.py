"""Prompt 4, section 1: single-post scheduling (schedule, submit, approve, reschedule, cancel, range listing).

The scheduling clock is frozen at 2026-12-20 12:00Z (``schedflow.freeze``); January 2027 is "next month".
Nothing here dispatches: PENDING is only a saved schedule.
"""

from __future__ import annotations

import threading

from sqlalchemy import func, select

from flipos_instagram.models import PostRevision, ScheduledPost
from flipos_instagram.scheduling import eligibility
from flipos_instagram.settings import get_settings
from tests.support import mediaflow as mf
from tests.support import schedflow as sf


def _post(db, pid) -> ScheduledPost:
    db.expire_all()
    return db.get(ScheduledPost, pid)


def _setup(world, session_for, sim, monkeypatch, **kw):
    clock = sf.freeze(monkeypatch)
    s, cid, dest = sf.connect(world, session_for, sim, **kw)
    asset = sf.images(s, cid, ["beans.jpg"])["beans.jpg"]
    return clock, s, cid, dest, asset


def test_schedule_resolves_kolkata_new_year_and_lists_it_by_month_without_moving_it(world, session_for, sim,
                                                                                      monkeypatch, db):
    # T4-07: 2027-01-01 00:15 Asia/Kolkata is 2026-12-31 18:45Z; it belongs to January in Kolkata only.
    _, s, cid, dest, asset = _setup(world, session_for, sim, monkeypatch)
    d = sf.image_draft(s, cid, asset, "New year, first pour.")
    r = sf.schedule(s, cid, d, dest, sf.when("2027-01-01", "00:15", "Asia/Kolkata"))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "PENDING" and out["simulation_only"] is True
    assert out["schedule"]["utc"] == "2026-12-31T18:45:00Z"
    assert (out["schedule"]["local_date"], out["schedule"]["local_time"], out["schedule"]["utc_offset"]) == \
        ("2027-01-01", "00:15", "+05:30")
    assert out["destination"]["environment"] == "simulated" and out["destination"]["account_id"].startswith("sim:")
    assert out["revision"] == 2 and out["scheduled_revision"] == 2 and out["generation"] == 2

    def month(m, tz):
        q = s.client.get(f"/api/clients/{cid}/schedule", params={"month": m, "tz": tz})
        assert q.status_code == 200, q.text
        return q.json()

    jan_kol = month("2027-01", "Asia/Kolkata")
    assert [i["id"] for i in jan_kol["items"]] == [d["id"]] and jan_kol["counts"] == {"PENDING": 1}
    assert jan_kol["range_start_utc"] == "2026-12-31T18:30:00Z"  # half-open, local month start
    assert jan_kol["items"][0]["schedule"]["display"]["local_date"] == "2027-01-01"
    assert month("2027-01", "UTC")["items"] == []                       # December in UTC
    dec_utc = month("2026-12", "UTC")
    assert [i["id"] for i in dec_utc["items"]] == [d["id"]]
    assert dec_utc["items"][0]["schedule"]["utc"] == "2026-12-31T18:45:00Z"  # display never moves the instant
    # historical revision 1 is untouched (no time, no target); revision 2 holds the schedule
    revs = {r.revision_no: r for r in db.execute(select(PostRevision).where(PostRevision.post_id == d["id"])).scalars()}
    assert revs[1].scheduled_at is None and revs[1].target_account_id is None
    assert revs[2].tz_name == "Asia/Kolkata" and revs[2].utc_offset_minutes == 330
    assert revs[2].target_environment == "simulated" and revs[2].profile_version


def test_nonexistent_london_time_is_rejected_and_nothing_changes(world, session_for, sim, monkeypatch, db):
    # T4-05
    _, s, cid, dest, asset = _setup(world, session_for, sim, monkeypatch)
    d = sf.image_draft(s, cid, asset)
    r = sf.schedule(s, cid, d, dest, sf.when("2027-03-28", "01:30"))
    assert r.status_code == 422
    e = r.json()["error"]
    assert e["code"] == "not_schedulable" and e["details"]["problems"][0]["code"] == "nonexistent_local_time"
    p = _post(db, d["id"])
    assert (p.status, p.current_revision_no, p.version, p.scheduled_at) == ("DRAFT", 1, 1, None)


def test_ambiguous_london_time_needs_an_offset_and_each_offset_is_a_different_instant(world, session_for, sim,
                                                                                    monkeypatch):
    # T4-06
    _, s, cid, dest, asset = _setup(world, session_for, sim, monkeypatch)
    d1, d2 = sf.image_draft(s, cid, asset, "first"), sf.image_draft(s, cid, asset, "second")
    r = sf.schedule(s, cid, d1, dest, sf.when("2027-10-31", "01:30"))
    assert r.status_code == 422
    prob = r.json()["error"]["details"]["problems"][0]
    assert prob["code"] == "ambiguous_local_time" and "+01:00" in prob["fix"] and "+00:00" in prob["fix"]
    bst = sf.schedule(s, cid, d1, dest, sf.when("2027-10-31", "01:30", offset="+01:00"))
    gmt = sf.schedule(s, cid, d2, dest, sf.when("2027-10-31", "01:30", offset="+00:00"))
    assert bst.json()["schedule"]["utc"] == "2027-10-31T00:30:00Z"
    assert gmt.json()["schedule"]["utc"] == "2027-10-31T01:30:00Z"
    bad = sf.schedule(s, cid, sf.image_draft(s, cid, asset), dest, sf.when("2027-10-31", "01:30", offset="+02:00"))
    assert bad.json()["error"]["details"]["problems"][0]["code"] == "offset_mismatch"


def test_invalid_dates_offsets_zones_leap_day_and_zone_change(world, session_for, sim, monkeypatch, db):
    # T4-11 (leap day, invalid offset, account zone change; overlapping slots are in the import tests)
    _, s, cid, dest, asset = _setup(world, session_for, sim, monkeypatch)
    d = sf.image_draft(s, cid, asset)
    cases = {("2027-02-29", "09:00", "Europe/London", None): "invalid_date",
             ("2027-01-10", "24:00", "Europe/London", None): "invalid_time",
             ("2027-01-10", "09:00", "Mars/Olympus", None): "unknown_timezone",
             ("2027-01-10", "09:00", "Europe/London", "+15:00"): "invalid_offset",
             ("2027-01-10", "09:00", "Europe/London", "+05:30"): "offset_mismatch",
             ("2026-12-20", "12:03", "UTC", None): "time_not_in_future",
             ("2028-02-29", "09:00", "Europe/London", None): "time_too_far"}
    for (day, t, tz, off), code in cases.items():
        r = sf.schedule(s, cid, d, dest, sf.when(day, t, tz, off))
        assert r.status_code == 422 and r.json()["error"]["details"]["problems"][0]["code"] == code, (day, t, r.text)
    assert _post(db, d["id"]).current_revision_no == 1  # no failed attempt wrote anything
    monkeypatch.setattr(get_settings(), "schedule_max_horizon_days", 500)
    leap = sf.schedule(s, cid, d, dest, sf.when("2028-02-29", "09:00"))
    assert leap.status_code == 200 and leap.json()["schedule"]["utc"] == "2028-02-29T09:00:00Z"
    # the client's zone changes: the saved instant and its original zone stay; only the display follows
    world.clients["a"].timezone = "America/New_York"
    db.merge(world.clients["a"])
    db.commit()
    got = s.client.get(f"/api/clients/{cid}/schedule", params={"month": "2028-02"}).json()
    item = got["items"][0]
    assert got["display_timezone"] == "America/New_York"
    assert item["schedule"]["utc"] == "2028-02-29T09:00:00Z" and item["schedule"]["timezone"] == "Europe/London"
    assert item["schedule"]["display"]["local_time"] == "04:00"


def test_destination_must_be_the_confirmed_simulated_account(world, session_for, sim, monkeypatch, db):
    clock = sf.freeze(monkeypatch)
    alice = session_for(world.email("alice"), world.password)
    cid = str(world.clients["a"].id)
    asset = sf.images(alice, cid, ["beans.jpg"])["beans.jpg"]
    d = sf.image_draft(alice, cid, asset)
    seed = {"connection_id": str(world.conns["a"].id), "connection_generation": 1}
    r = sf.schedule(alice, cid, d, seed, sf.when("2027-01-10", "09:00"))  # seed placeholder only
    assert r.status_code == 422 and r.json()["error"]["details"]["problems"][0]["code"] == "not_connected"
    _, _, dest = sf.connect(world, session_for, sim)
    stale = dict(dest, connection_generation=dest["connection_generation"] + 1)
    r = sf.schedule(alice, cid, d, stale, sf.when("2027-01-10", "09:00"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "target_changed"
    # simulated provider switched off (disabled mode): drafts still work, schedules are refused
    monkeypatch.setattr(get_settings(), "instagram_provider_mode", "disabled")
    r = sf.schedule(alice, cid, d, dest, sf.when("2027-01-10", "09:00"))
    assert r.status_code == 422 and r.json()["error"]["details"]["problems"][0]["code"] == "simulation_not_enabled"
    assert mf.create_draft(alice, cid, caption="still fine").status_code == 201
    assert _post(db, d["id"]).status == "DRAFT"
    del clock


def test_approval_flow_and_edit_or_reorder_resets_approval_and_old_tasks(world, session_for, sim, monkeypatch, db):
    # T4-08 on the review-required client (Birch): carol is admin (submit + approve).
    clock, s, cid, dest, _ = _setup(world, session_for, sim, monkeypatch, who="carol", client="b",
                                    username="birch_creator_sim")
    ids = sf.images(s, cid, ["c1.jpg", "c2.jpg", "c3.jpg"])
    r = mf.create_draft(s, cid, caption="three", fmt="CAROUSEL", media=[ids["c1.jpg"], ids["c2.jpg"], ids["c3.jpg"]])
    d = r.json()
    direct = sf.schedule(s, cid, d, dest, sf.when("2027-01-05", "10:00"))
    assert direct.status_code == 409  # review required: no direct schedule
    sub = sf.schedule(s, cid, d, dest, sf.when("2027-01-05", "10:00"), op="submit")
    assert sub.status_code == 200 and sub.json()["status"] == "AWAITING_APPROVAL"
    out = sub.json()
    ok = s.client.post(f"/api/clients/{cid}/drafts/{d['id']}/approve", headers=s.h(),
                       json={"expected_version": out["version"], "revision_no": out["revision"]})
    assert ok.status_code == 200 and ok.json()["status"] == "PENDING"
    p = _post(db, d["id"])
    assert p.approved_revision_no == p.current_revision_no and p.approved_generation == p.generation
    conn = db.get(type(world.conns["b"]), p.target_connection_id)
    task = eligibility.task_for(p)
    due, gen1, rev1 = p.scheduled_at, p.generation, p.current_revision_no
    assert eligibility.evaluate(p, conn, task, now=due, requires_approval=True).eligible
    assert eligibility.evaluate(p, conn, task, now=clock.at, requires_approval=True).reason == "not_due"

    # edit the caption: approval reset, back to review, new generation; the old task cannot qualify
    e = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s.h(),
                       json={"caption": "three, edited", "expected_revision": rev1})
    assert e.status_code == 200 and e.json()["status"] == "AWAITING_APPROVAL", e.text
    p2 = _post(db, d["id"])
    assert p2.approved_revision_no is None and p2.generation == gen1 + 1
    assert eligibility.evaluate(p2, conn, task, now=due, requires_approval=True).reason in ("not_pending",
                                                                                            "stale_generation")
    ok2 = s.client.post(f"/api/clients/{cid}/drafts/{d['id']}/approve", headers=s.h(),
                        json={"expected_version": e.json()["version"], "revision_no": e.json()["revision"]})
    assert ok2.status_code == 200
    p3 = _post(db, d["id"])
    task3 = eligibility.task_for(p3)
    assert eligibility.evaluate(p3, conn, task, now=due, requires_approval=True).reason == "stale_generation"
    assert eligibility.evaluate(p3, conn, task3, now=due, requires_approval=True).eligible

    # reorder the carousel: same effect
    rr = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s.h(),
                        json={"caption": "three, edited", "expected_revision": p3.current_revision_no,
                              "media": [ids["c3.jpg"], ids["c1.jpg"], ids["c2.jpg"]]})
    assert rr.status_code == 200 and rr.json()["status"] == "AWAITING_APPROVAL"
    p4 = _post(db, d["id"])
    assert p4.approved_revision_no is None
    assert eligibility.evaluate(p4, conn, task3, now=due, requires_approval=True).eligible is False
    assert [m["asset_id"] for m in rr.json()["media"]] == [ids["c3.jpg"], ids["c1.jpg"], ids["c2.jpg"]]


def test_edit_of_a_saved_schedule_without_review_bumps_generation_and_cannot_break_it(world, session_for, sim,
                                                                                    monkeypatch, db):
    _, s, cid, dest, asset = _setup(world, session_for, sim, monkeypatch)
    d = sf.image_draft(s, cid, asset)
    out = sf.schedule(s, cid, d, dest, sf.when("2027-01-10", "09:00")).json()
    before = _post(db, d["id"])
    task, gen0 = eligibility.task_for(before), before.generation
    e = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s.h(),
                       json={"caption": "x" * 2300, "expected_revision": out["revision"]})
    assert e.status_code == 422 and e.json()["error"]["details"]["problems"][0]["code"] == "caption_too_long"
    assert _post(db, d["id"]).current_revision_no == out["revision"]  # nothing truncated, nothing written
    ok = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s.h(),
                        json={"caption": "better", "expected_revision": out["revision"]})
    assert ok.status_code == 200 and ok.json()["status"] == "PENDING"
    after = _post(db, d["id"])
    assert after.generation == gen0 + 1 and after.scheduled_revision_no == after.current_revision_no
    conn = db.get(type(world.conns["a"]), after.target_connection_id)
    assert eligibility.evaluate(after, conn, task, now=after.scheduled_at,
                                requires_approval=False).reason == "stale_generation"


def test_reschedule_and_cancel_keep_history(world, session_for, sim, monkeypatch, db):
    _, s, cid, dest, asset = _setup(world, session_for, sim, monkeypatch)
    d = sf.image_draft(s, cid, asset)
    out = sf.schedule(s, cid, d, dest, sf.when("2027-01-10", "09:00")).json()
    rs = sf.schedule(s, cid, out, dest, sf.when("2027-01-12", "18:30"), op="reschedule")
    assert rs.status_code == 200 and rs.json()["schedule"]["utc"] == "2027-01-12T18:30:00Z"
    assert rs.json()["generation"] == out["generation"] + 1 and rs.json()["revision"] == out["revision"] + 1
    stale = sf.schedule(s, cid, out, dest, sf.when("2027-01-13", "18:30"), op="reschedule")
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    c = s.client.post(f"/api/clients/{cid}/drafts/{d['id']}/cancel", headers=s.h(),
                      json={"expected_version": rs.json()["version"]})
    assert c.status_code == 200 and c.json()["status"] == "CANCELLED"
    n = db.execute(select(func.count()).select_from(PostRevision).where(PostRevision.post_id == d["id"])).scalar_one()
    assert n == 3  # draft, scheduled, rescheduled: all kept
    assert s.client.get(f"/api/clients/{cid}/schedule", params={"month": "2027-01", "status": "CANCELLED"}
                        ).json()["total"] == 1


def test_scheduling_authorization_and_tenancy(world, session_for, sim, monkeypatch, db):
    # T4-12 / T4-16 (single post): other tenant 404, viewer 403, editor cannot approve, CSRF required.
    _, alice, cid, dest, asset = _setup(world, session_for, sim, monkeypatch)
    d = sf.image_draft(alice, cid, asset)
    carol = session_for(world.email("carol"), world.password)
    dave = session_for(world.email("dave"), world.password)
    bob = session_for(world.email("bob"), world.password)
    w = sf.when("2027-01-10", "09:00")
    assert sf.schedule(carol, cid, d, dest, w).status_code == 404
    assert carol.client.get(f"/api/clients/{cid}/schedule", params={"month": "2027-01"}).status_code == 404
    assert sf.schedule(dave, cid, d, dest, w).status_code == 403
    assert alice.client.post(f"/api/clients/{cid}/drafts/{d['id']}/schedule", headers={},
                             json={"expected_version": 1, "when": w, "destination": dest}).status_code == 403
    for op, body in (("approve", {"expected_version": 1, "revision_no": 1}), ("cancel", {"expected_version": 1})):
        assert carol.client.post(f"/api/clients/{cid}/drafts/{d['id']}/{op}", headers=carol.h(),
                                 json=body).status_code == 404
    assert bob.client.post(f"/api/clients/{cid}/drafts/{d['id']}/approve", headers=bob.h(),
                           json={"expected_version": 1, "revision_no": 1}).status_code == 403
    assert _post(db, d["id"]).status == "DRAFT"


def test_approval_after_due_time_fails_and_concurrent_edit_vs_approve_leaves_one_version(world, session_for, sim,
                                                                                        monkeypatch, db, make_client):
    # T4-16
    clock, s, cid, dest, asset = _setup(world, session_for, sim, monkeypatch, who="carol", client="b",
                                        username="birch_creator_sim")
    d = sf.image_draft(s, cid, asset)
    sub = sf.schedule(s, cid, d, dest, sf.when("2027-01-05", "10:00"), op="submit").json()
    clock.at = clock.at.replace(year=2027, month=1, day=5, hour=9, minute=58)
    late = s.client.post(f"/api/clients/{cid}/drafts/{d['id']}/approve", headers=s.h(),
                         json={"expected_version": sub["version"], "revision_no": sub["revision"]})
    assert late.status_code == 409 and late.json()["error"]["code"] == "approval_stale"
    assert _post(db, d["id"]).status == "AWAITING_APPROVAL"
    clock.at = sf.FROZEN

    s2 = session_for(world.email("carol"), world.password)
    results: dict = {}
    barrier = threading.Barrier(2)

    def approve():
        barrier.wait()
        results["approve"] = s.client.post(f"/api/clients/{cid}/drafts/{d['id']}/approve", headers=s.h(),
                                           json={"expected_version": sub["version"], "revision_no": sub["revision"]})

    def edit():
        barrier.wait()
        results["edit"] = s2.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s2.h(),
                                          json={"caption": "edited meanwhile", "expected_revision": sub["revision"]})

    ts = [threading.Thread(target=approve), threading.Thread(target=edit)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert results["edit"].status_code == 200
    p = _post(db, d["id"])
    # one consistent version: either the approval came first and the edit reset it, or the approval lost
    assert p.status == "AWAITING_APPROVAL" and p.approved_revision_no is None and p.approved_generation is None
    assert results["approve"].status_code in (200, 409)
