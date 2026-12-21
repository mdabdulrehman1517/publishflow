"""Prompt 4, sections 2-3: the monthly CSV import (preview -> one confirmed commit -> receipt).

Clock frozen at 2026-12-20 12:00Z; the fixture is January 2027 (31 rows, row 5 a 3-item carousel).
"""

from __future__ import annotations

import csv
import io
import threading
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text, update

from flipos_instagram.db import get_engine
from flipos_instagram.media import cleanup
from flipos_instagram.media import storage as st
from flipos_instagram.models import (
    ImportBatch,
    ImportPreview,
    ImportRecord,
    Membership,
    PostMediaItem,
    PostRevision,
    ScheduledPost,
    UploadAsset,
)
from flipos_instagram.settings import get_settings
from tests.support import schedflow as sf


def _posts(db) -> int:
    db.expire_all()
    return db.execute(select(func.count()).select_from(ScheduledPost)).scalar_one()


def _month(world, session_for, sim, monkeypatch, **kw):
    clock = sf.freeze(monkeypatch)
    s, cid, dest = sf.connect(world, session_for, sim, **kw)
    ids = sf.images(s, cid, sf.MONTH_FILES)
    return clock, s, cid, dest, ids


def _ok_preview(s, cid, ids, rows=None, **extra) -> dict:
    r = sf.preview(s, cid, sf.to_csv(rows or sf.month_rows()), ids.values(), **extra)
    assert r.status_code == 201, r.text
    return r.json()


def test_t4_01_missing_file_is_named_and_nothing_is_scheduled(world, session_for, sim, monkeypatch, db):
    _, s, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    pv = _ok_preview(s, cid, ids, sf.month_rows(missing_row=17))
    assert pv["can_commit"] is False and pv["posts_created"] == 0 and pv["simulation_only"] is True
    assert pv["counts"]["rows"] == 31 and pv["counts"]["errors"] == 1 and pv["counts"]["create"] == 30
    bad = [r for r in pv["rows"] if r["problems"]]
    assert [(r["row"], r["external_id"]) for r in bad] == [(17, "acme-2027-01-17")]
    p = bad[0]["problems"][0]
    assert p["code"] == "missing_asset" and p["field"] == "asset_names[1]" and "missing-photo.jpg" in p["message"]
    assert p["fix"]
    assert pv["destination"]["handle"] == "acme_roastery_sim" and pv["destination"]["environment"] == "simulated"
    assert _posts(db) == 0
    r = sf.commit(s, cid, pv)
    assert r.status_code == 409 and r.json()["error"]["code"] == "import_invalid"
    assert _posts(db) == 0
    errs = s.client.get(f"/api/clients/{cid}/imports/previews/{pv['id']}/errors.csv")
    assert errs.status_code == 200 and errs.headers["content-type"].startswith("text/csv")
    assert "missing_asset" in errs.text and "acme-2027-01-17" in errs.text


def test_t4_02_31_posts_with_carousel_order_preserved(world, session_for, sim, monkeypatch, db):
    _, s, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    pv = _ok_preview(s, cid, ids)
    assert pv["can_commit"] and pv["counts"]["create"] == 31 and pv["status_after_commit"] == "PENDING"
    row5 = next(r for r in sf.all_rows(s, cid, pv) if r["row"] == sf.CAROUSEL_ROW)
    assert [m["name"] for m in row5["media"]] == ["cup-1.jpg", "cup-2.jpg", "cup-3.jpg"]
    assert row5["local"] == {"local_date": "2027-01-05", "local_time": "09:00", "timezone": "Europe/London",
                             "utc_offset": "+00:00"} and row5["utc"] == "2027-01-05T09:00:00Z"
    r = sf.commit(s, cid, pv, key="jan-commit-1")
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["counts"] == {"rows": 31, "created": 31, "unchanged": 0, "kept": 0}
    assert _posts(db) == 31
    post = db.execute(select(ScheduledPost).where(ScheduledPost.external_id == "acme-2027-01-05")).scalar_one()
    rev = db.execute(select(PostRevision).where(PostRevision.post_id == post.id)).scalar_one()
    order = db.execute(select(PostMediaItem.asset_id).where(PostMediaItem.revision_id == rev.id)
                       .order_by(PostMediaItem.position)).scalars().all()
    assert [str(a) for a in order] == [ids["cup-1.jpg"], ids["cup-2.jpg"], ids["cup-3.jpg"]]
    assert (post.status, post.format, post.target_environment) == ("PENDING", "CAROUSEL", "simulated")
    assert post.target_account_id.startswith("sim:") and post.import_batch_id is not None
    recs = s.client.get(f"/api/clients/{cid}/imports/batches/{b['id']}/records", params={"limit": 10, "offset": 30})
    assert recs.json()["total"] == 31 and recs.json()["items"][0]["row"] == 31
    month = s.client.get(f"/api/clients/{cid}/schedule", params={"month": "2027-01", "tz": "Europe/London",
                                                                 "limit": 100}).json()
    assert month["total"] == 31 and month["counts"] == {"PENDING": 31}


def test_t4_03_lost_response_retry_and_reimport_create_no_duplicates(world, session_for, sim, monkeypatch, db):
    clock, s, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    pv = _ok_preview(s, cid, ids)
    first = sf.commit(s, cid, pv, key="lost-response-key")
    assert first.status_code == 201
    # the browser never saw that response; it retries with the same key after the preview expired
    clock.advance(hours=2)
    again = sf.commit(s, cid, pv, key="lost-response-key")
    assert again.status_code == 200 and again.headers.get("Idempotent-Replayed") == "true"
    assert again.json()["id"] == first.json()["id"]
    found = s.client.get(f"/api/clients/{cid}/imports/batches", params={"idempotency_key": "lost-response-key"})
    assert found.status_code == 200 and found.json()["id"] == first.json()["id"]
    assert _posts(db) == 31
    # the same file imported again under a new key: every row is unchanged, nothing new
    clock.at = sf.FROZEN
    pv2 = _ok_preview(s, cid, ids)
    assert pv2["counts"]["unchanged"] == 31 and pv2["counts"]["create"] == 0 and pv2["can_commit"]
    r2 = sf.commit(s, cid, pv2, key="second-key")
    assert r2.status_code == 201 and r2.json()["counts"] == {"rows": 31, "created": 0, "unchanged": 31, "kept": 0}
    assert _posts(db) == 31
    # the first key with a different request is refused
    reuse = sf.commit(s, cid, pv2, key="lost-response-key")
    assert reuse.status_code == 409 and reuse.json()["error"]["code"] == "idempotency_key_reused"
    # the same files uploaded again (new asset ids, same bytes) are the same media: still unchanged
    again_ids = sf.images(s, cid, sf.MONTH_FILES)
    assert set(again_ids.values()).isdisjoint(ids.values())
    pv3 = _ok_preview(s, cid, again_ids)
    assert pv3["counts"]["unchanged"] == 31 and pv3["counts"]["errors"] == 0


def test_t4_04_stale_commit_is_rejected_atomically(world, session_for, sim, monkeypatch, db):
    clock, alice, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    # (a) an asset changed after review
    pv = _ok_preview(alice, cid, ids)
    db.execute(update(UploadAsset).where(UploadAsset.id == ids["cup-2.jpg"])
               .values(status="PURGED", purged_at=func.now()))
    db.commit()
    r = sf.commit(alice, cid, pv)
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "asset_changed"
    assert _posts(db) == 0
    db.execute(update(UploadAsset).where(UploadAsset.id == ids["cup-2.jpg"]).values(status="READY", purged_at=None))
    db.commit()
    # (b) permission lost: bob previews as editor, is demoted before committing
    bob = session_for(world.email("bob"), world.password)
    pvb = _ok_preview(bob, cid, ids)
    db.execute(update(Membership).where(Membership.user_id == world.users["bob"].id).values(role="viewer"))
    db.commit()
    r = sf.commit(bob, cid, pvb)
    assert r.status_code == 403 and _posts(db) == 0
    # (c) time passed: the first row is 10 minutes ahead at review and only 4 minutes ahead at commit
    rows = sf.month_rows()
    rows[0][5:9] = ["2026-12-20", "12:10", "UTC", ""]
    pvt = _ok_preview(alice, cid, ids, rows)
    assert pvt["can_commit"]
    clock.advance(minutes=6)
    r = sf.commit(alice, cid, pvt)
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "time_passed"
    assert r.json()["error"]["details"]["rows"] == [1] and _posts(db) == 0


def test_t4_09_quoted_multiline_unicode_caption_round_trips(world, session_for, sim, monkeypatch, db):
    _, s, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    caption = 'Roast day, "small batch", big flavour.\nLine two: ☕🔥 café — naïve\n\nLast line, with, commas'
    rows = sf.month_rows()[:1]
    rows[0][3], rows[0][4] = caption, "#coffee #café_life #☕"
    text_ = sf.to_csv(rows, bom=True)
    assert '"' in text_ and "\n" in caption
    pv = _ok_preview(s, cid, ids, rows)
    # '#☕' is not a word hashtag: reported, not dropped or fixed
    assert pv["rows"][0]["problems"][0]["code"] == "invalid_hashtag"
    rows[0][4] = "#coffee #café_life"
    pv = sf.preview(s, cid, text_.replace("#coffee #café_life #☕", "#coffee #café_life"), ids.values()).json()
    assert pv["bom"] is True
    row = pv["rows"][0]
    assert row["caption"] == caption + "\n\n#coffee #café_life"
    stats = row["caption_stats"]
    assert stats["hashtags"] == 2 and stats["lines"] == 6 and stats["characters"] == len(row["caption"])
    assert stats["utf16_units"] == stats["characters"] + 1  # 🔥 is outside the BMP
    r = sf.commit(s, cid, pv)
    assert r.status_code == 201
    post = db.execute(select(ScheduledPost).where(ScheduledPost.external_id == rows[0][0])).scalar_one()
    rev = db.execute(select(PostRevision).where(PostRevision.post_id == post.id)).scalar_one()
    assert rev.composed_text == caption + "\n\n#coffee #café_life"


def test_t4_10_identical_names_malformed_csv_formulas_paths_and_safe_exports(world, session_for, sim, monkeypatch,
                                                                             db):
    _, s, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    twins = [sf.images(s, cid, ["same.jpg"])["same.jpg"], sf.images(s, cid, ["same.jpg"])["same.jpg"]]
    rows = sf.month_rows()[:6]
    rows[0][2] = "same.jpg"
    rows[1][3] = '=HYPERLINK("http://evil.example","click")'
    rows[2][2] = "../photos/beans-1.jpg"
    rows[3][2] = "https://cdn.example/beans-1.jpg"
    rows[4][0] = rows[5][0]
    allids = [*ids.values(), *twins]
    pv = _ok_preview(s, cid, {i: i for i in allids}, rows)
    by_row = {r["row"]: r for r in pv["rows"]}
    amb = by_row[1]["problems"][0]
    assert amb["code"] == "ambiguous_asset_name" and {o["asset_id"] for o in amb["options"]} == set(twins)
    assert [w["code"] for w in by_row[2]["warnings"]] == ["formula_like_text"] and not by_row[2]["problems"]
    assert by_row[2]["caption"].startswith("=HYPERLINK")  # kept as text, never evaluated
    assert by_row[3]["problems"][0]["code"] == "asset_name_is_path"
    assert by_row[4]["problems"][0]["code"] == "asset_name_is_url"
    assert {p["code"] for p in by_row[5]["problems"]} == {"duplicate_external_id"}
    assert {p["code"] for p in by_row[6]["problems"]} == {"duplicate_external_id"}
    assert pv["counts"]["rows"] == 6 and not pv["can_commit"] and _posts(db) == 0
    export = s.client.get(f"/api/clients/{cid}/imports/previews/{pv['id']}/errors.csv").text
    cells = [c for r in csv.reader(io.StringIO(export.lstrip("\ufeff"))) for c in r]
    assert "'=HYPERLINK(\"http://evil.example\",\"click\")" in cells
    assert not any(c.startswith(("=", "+", "-", "@")) for c in cells)
    # explicit disambiguation resolves the twin
    pv2 = _ok_preview(s, cid, {i: i for i in allids}, rows[:3], disambiguation={"same.jpg": twins[1]})
    r1 = pv2["rows"][0]
    assert not r1["problems"] and r1["media"][0]["asset_id"] == twins[1]
    # malformed CSV and a wrong header are refused as files, with the line
    bad = sf.preview(s, cid, sf.to_csv(rows[:1]) + 'x,IMAGE,"unclosed,cap\n', ids.values())
    assert bad.status_code == 422 and bad.json()["error"]["details"]["code"] == "malformed_csv"
    hdr = sf.preview(s, cid, sf.to_csv(rows[:1], header=["external_id", "format"]), ids.values())
    assert hdr.status_code == 422 and hdr.json()["error"]["details"]["code"] == "header_mismatch"
    tpl = s.client.get(f"/api/clients/{cid}/imports/template.csv")
    assert tpl.status_code == 200 and tpl.text.lstrip("\ufeff").startswith('"external_id","format"')
    assert _posts(db) == 0


def test_t4_11_overlapping_slots_and_dst_rows_in_one_file(world, session_for, sim, monkeypatch, db):
    _, s, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    rows = sf.month_rows()[:4]
    rows[1][5:7] = rows[0][5:7]                       # same minute as row 1
    rows[2][5:9] = ["2027-03-28", "01:30", "Europe/London", ""]   # does not exist
    rows[3][5:9] = ["2027-10-31", "01:30", "Europe/London", "+00:00"]  # explicit second 01:30
    pv = _ok_preview(s, cid, ids, rows)
    r = {x["row"]: x for x in pv["rows"]}
    assert "same_slot" in [w["code"] for w in r[1]["warnings"]] and "same_slot" in [w["code"] for w in r[2]["warnings"]]
    assert r[3]["problems"][0]["code"] == "nonexistent_local_time"
    assert r[4]["utc"] == "2027-10-31T01:30:00Z" and not r[4]["problems"]
    assert pv["counts"]["errors"] == 1 and pv["counts"]["warnings"] == 2


def test_t4_12_other_tenant_and_roles_learn_nothing(world, session_for, sim, monkeypatch, db):
    _, alice, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    bob = session_for(world.email("bob"), world.password)
    pv = _ok_preview(bob, cid, ids)
    carol = session_for(world.email("carol"), world.password)   # Birch admin
    dave = session_for(world.email("dave"), world.password)     # Acme viewer
    assert sf.preview(carol, cid, sf.to_csv(sf.month_rows()), ids.values()).status_code == 404
    assert sf.commit(carol, cid, pv).status_code == 404
    base = f"/api/clients/{cid}/imports"
    for path in (f"/previews/{pv['id']}", f"/previews/{pv['id']}/errors.csv", "/template.csv",
                 "/batches?idempotency_key=x"):
        assert carol.client.get(base + path).status_code == 404, path
    # carol's own client cannot reach Acme's preview either
    bcid = str(world.clients["b"].id)
    assert carol.client.get(f"/api/clients/{bcid}/imports/previews/{pv['id']}").status_code == 404
    assert sf.commit(carol, bcid, pv).status_code in (404, 409, 422)
    assert dave.client.post(f"{base}/previews", headers=dave.h(), json={"csv_text": "x"}).status_code == 403
    assert sf.commit(dave, cid, pv).status_code == 403
    # previews are the reviewer's own; alice (same client) cannot see or commit bob's review
    assert alice.client.get(f"{base}/previews/{pv['id']}").status_code == 404
    assert sf.commit(alice, cid, pv).status_code == 404
    # membership removed mid-review: bob's commit fails and nothing is created
    db.execute(delete(Membership).where(Membership.user_id == world.users["bob"].id))
    db.commit()
    assert sf.commit(bob, cid, pv).status_code == 404
    assert _posts(db) == 0
    # receipts: a committed batch is visible to same-client readers, never to another client
    pva = _ok_preview(alice, cid, ids)
    b = sf.commit(alice, cid, pva, key="acme-batch").json()
    assert dave.client.get(f"{base}/batches/{b['id']}").status_code == 200
    assert dave.client.get(f"{base}/batches/{b['id']}/records").json()["total"] == 31
    assert carol.client.get(f"{base}/batches/{b['id']}").status_code == 404
    assert carol.client.get(f"/api/clients/{bcid}/imports/batches/{b['id']}").status_code == 404
    assert carol.client.get(f"/api/clients/{bcid}/imports/batches",
                            params={"idempotency_key": "acme-batch"}).status_code == 404
    any_post = db.execute(select(ScheduledPost.id).limit(1)).scalar_one()
    assert carol.client.post(f"/api/clients/{bcid}/drafts/{any_post}/approve", headers=carol.h(),
                             json={"expected_version": 1, "revision_no": 1}).status_code == 404


def test_t4_13_concurrent_commits_converge_and_a_failure_at_row_30_leaves_nothing(world, session_for, sim,
                                                                                 monkeypatch, db):
    _, s, cid, dest, ids = _month(world, session_for, sim, monkeypatch)
    pv = _ok_preview(s, cid, ids)
    # forced database failure while writing row 30: the whole commit rolls back
    with get_engine().begin() as c:
        c.execute(text("CREATE FUNCTION t4_fail() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                       "IF NEW.external_id = 'acme-2027-01-30' THEN RAISE EXCEPTION 't4-13 forced'; END IF; "
                       "RETURN NEW; END $$"))
        c.execute(text("CREATE TRIGGER t4_fail BEFORE INSERT ON scheduled_posts FOR EACH ROW EXECUTE FUNCTION t4_fail()"))
    try:
        from fastapi.testclient import TestClient

        from flipos_instagram.main import app
        raw = TestClient(app, base_url="http://localhost:3000", raise_server_exceptions=False)
        raw.cookies = s.client.cookies
        r = raw.post(f"/api/clients/{cid}/imports/commits", headers=s.h("fail-key"),
                     json={"preview_id": pv["id"], "content_hash": pv["content_hash"],
                           "destination": {"connection_id": dest["connection_id"],
                                           "connection_generation": dest["connection_generation"]}})
        assert r.status_code == 500
    finally:
        with get_engine().begin() as c:
            c.execute(text("DROP TRIGGER t4_fail ON scheduled_posts"))
            c.execute(text("DROP FUNCTION t4_fail()"))
    assert _posts(db) == 0
    assert db.execute(select(func.count()).select_from(ImportBatch)).scalar_one() == 0
    assert db.execute(select(func.count()).select_from(ImportRecord)).scalar_one() == 0

    # same key from two tabs at once: one effect, one receipt
    s2 = session_for(world.email("alice"), world.password)
    out: dict = {}
    gate = threading.Barrier(2)

    def go(name, sess, key):
        gate.wait()
        out[name] = sf.commit(sess, cid, pv, key=key)

    ts = [threading.Thread(target=go, args=("a", s, "same-key")), threading.Thread(target=go, args=("b", s2, "same-key"))]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert sorted(r.status_code for r in out.values()) == [200, 201]
    assert out["a"].json()["id"] == out["b"].json()["id"] and _posts(db) == 31
    # different keys racing on a fresh review: one wins, the other is told where the receipt is
    pv2 = _ok_preview(s, cid, ids)
    gate2 = threading.Barrier(2)

    def go2(name, sess, key):
        gate2.wait()
        out[name] = sf.commit(sess, cid, pv2, key=key)

    ts = [threading.Thread(target=go2, args=("c", s, "k-1")), threading.Thread(target=go2, args=("d", s, "k-2"))]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    codes = sorted(out[k].status_code for k in "cd")
    assert codes == [201, 409]
    loser = out["c"] if out["c"].status_code == 409 else out["d"]
    winner = out["d"] if loser is out["c"] else out["c"]
    assert loser.json()["error"]["code"] == "preview_committed"
    assert loser.json()["error"]["details"]["batch_id"] == winner.json()["id"]
    assert _posts(db) == 31


def test_t4_14_disconnect_or_reconnect_between_preview_and_commit_requires_new_review(world, session_for, sim,
                                                                                    monkeypatch, db):
    _, s, cid, dest, ids = _month(world, session_for, sim, monkeypatch)
    pv = _ok_preview(s, cid, ids)
    r = s.client.post(f"/api/clients/{cid}/instagram/disconnect", headers=s.h(),
                      json={"expected_generation": dest["connection_generation"], "confirm": True})
    assert r.status_code == 200
    r = sf.commit(s, cid, pv)
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "destination_changed"
    _, _, dest2 = sf.connect(world, session_for, sim)
    r = sf.commit(s, cid, pv, dest=dest2)
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "destination_changed"
    assert _posts(db) == 0
    pv2 = _ok_preview(s, cid, ids)
    assert pv2["destination"]["connection_generation"] == dest2["connection_generation"]
    assert sf.commit(s, cid, pv2).status_code == 201 and _posts(db) == 31


def test_t4_15_replays_cannot_recreate_cancelled_or_overwrite_edited_and_receipt_survives_restart(
        world, session_for, sim, monkeypatch, db, make_client):
    clock, s, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    pv = _ok_preview(s, cid, ids)
    b = sf.commit(s, cid, pv, key="jan-original").json()

    def post(ext):
        db.expire_all()
        return db.execute(select(ScheduledPost).where(ScheduledPost.external_id == ext)).scalar_one()

    p3, p4 = post("acme-2027-01-03"), post("acme-2027-01-04")
    c = s.client.post(f"/api/clients/{cid}/drafts/{p3.id}/cancel", headers=s.h(), json={"expected_version": p3.version})
    assert c.status_code == 200
    e = s.client.patch(f"/api/clients/{cid}/drafts/{p4.id}", headers=s.h(),
                       json={"caption": "Edited by hand", "expected_revision": p4.current_revision_no})
    assert e.status_code == 200
    pv2 = _ok_preview(s, cid, ids)
    r = {x["external_id"]: x for x in sf.all_rows(s, cid, pv2)}
    assert r["acme-2027-01-03"]["outcome"] == "kept_cancelled" and r["acme-2027-01-04"]["outcome"] == "kept_edited"
    assert pv2["counts"]["unchanged"] == 29 and pv2["can_commit"]
    b2 = sf.commit(s, cid, pv2, key="jan-replay").json()
    assert b2["counts"] == {"rows": 31, "created": 0, "unchanged": 29, "kept": 2}
    assert post("acme-2027-01-03").status == "CANCELLED" and _posts(db) == 31
    rev = db.execute(select(PostRevision).where(PostRevision.post_id == p4.id)
                     .order_by(PostRevision.revision_no.desc()).limit(1)).scalar_one()
    assert rev.composed_text == "Edited by hand"
    # a changed row reusing an existing id needs review: it is an error, never an overwrite
    rows = sf.month_rows()
    rows[5][3] = "Day 6, new words."
    pv3 = _ok_preview(s, cid, ids, rows)
    r6 = next(x for x in sf.all_rows(s, cid, pv3) if x["row"] == 6)
    assert r6["outcome"] == "error" and r6["problems"][0]["code"] == "existing_changed" and not pv3["can_commit"]
    # an expired preview cannot be committed under a new key
    pv4 = _ok_preview(s, cid, ids)
    clock.advance(minutes=31)
    r = sf.commit(s, cid, pv4, key="too-late")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "preview_expired"
    # "restart": a brand-new client and session recover the original receipt by its key
    fresh = session_for(world.email("alice"), world.password)
    got = fresh.client.get(f"/api/clients/{cid}/imports/batches", params={"idempotency_key": "jan-original"})
    assert got.status_code == 200 and got.json()["id"] == b["id"]
    assert got.json()["counts"]["created"] == 31


def test_t4_19_cleanup_respects_open_reviews_and_oversized_imports_are_refused(world, session_for, sim, monkeypatch,
                                                                              db):
    _, s, cid, _dest, ids = _month(world, session_for, sim, monkeypatch)
    pv = _ok_preview(s, cid, ids)
    # cleanup compares with the database clock; the frozen test clock is in the past by now
    db.execute(update(ImportPreview).where(ImportPreview.id == pv["id"])
               .values(expires_at=datetime.now(UTC) + timedelta(minutes=30)))
    db.commit()
    storage = st.get_storage()
    rep = cleanup.run(db, storage, dry_run=False, scopes=("orphans",), client_id=uuid.UUID(cid), grace_hours=0)
    assert rep.orphan_assets_purged == [] and set(ids.values()) <= set(rep.kept_referenced)
    # once the review is closed (superseded) and nothing references them, retention may purge them
    db.execute(update(ImportPreview).where(ImportPreview.id == pv["id"]).values(status="SUPERSEDED"))
    db.commit()
    rep2 = cleanup.run(db, storage, dry_run=True, scopes=("orphans",), client_id=uuid.UUID(cid), grace_hours=0)
    assert set(rep2.orphan_assets_purged) == set(ids.values())
    # limits: bytes, rows, upload set, field size -- refused before anything is stored
    before = db.execute(select(func.count()).select_from(ImportPreview)).scalar_one()
    monkeypatch.setattr(get_settings(), "import_max_rows", 10)
    r = sf.preview(s, cid, sf.to_csv(sf.month_rows()), ids.values())
    assert r.status_code == 413 and r.json()["error"]["details"]["code"] == "too_many_rows"
    monkeypatch.setattr(get_settings(), "import_max_bytes", 2048)
    r = sf.preview(s, cid, sf.to_csv(sf.month_rows()) + "x" * 4096, ids.values())
    assert r.status_code == 413 and r.json()["error"]["details"]["code"] == "file_too_large"
    monkeypatch.setattr(get_settings(), "import_max_upload_set", 3)
    assert sf.preview(s, cid, sf.to_csv(sf.month_rows()[:1]), ids.values()).status_code == 413
    monkeypatch.setattr(get_settings(), "import_max_upload_set", 500)
    monkeypatch.setattr(get_settings(), "import_max_bytes", 1024 * 1024)
    monkeypatch.setattr(get_settings(), "import_max_field_chars", 100)
    rows = sf.month_rows()[:1]
    rows[0][3] = "x" * 101
    r = _ok_preview(s, cid, ids, rows)
    assert r["rows"][0]["problems"][0]["code"] == "field_too_long" and r["rows"][0]["caption"].startswith("x" * 101)
    huge = s.client.post(f"/api/clients/{cid}/imports/previews", headers=s.h(),
                         json={"csv_text": "a" * (16 * 1024 * 1024 + 1), "asset_ids": []})
    assert huge.status_code == 422  # schema bound, before parsing
    assert db.execute(select(func.count()).select_from(ImportPreview)).scalar_one() == before + 1
    assert _posts(db) == 0


def test_every_prompt4_route_needs_a_session_and_csrf(world, make_client, session_for):
    # T1-05 / T4-12: generated from the OpenAPI document, so a new scheduling or import route cannot
    # skip the guard unnoticed. No session -> 401; a session without the CSRF header -> 403 on writes.
    from flipos_instagram.main import app

    a, other = str(world.clients["a"].id), str(uuid.uuid4())
    marks = ("/imports", "/schedule", "/approve", "/submit", "/reschedule", "/drafts/{draft_id}/cancel")
    routes = {p: ops for p, ops in app.openapi()["paths"].items() if any(m in p for m in marks)}
    assert len(routes) >= 13, sorted(routes)
    anon = make_client()
    alice = session_for(world.email("alice"), world.password)
    checked = 0
    for path, ops in routes.items():
        url = path.replace("{client_id}", a)
        for name in ("draft_id", "preview_id", "batch_id"):
            url = url.replace("{" + name + "}", other)
        for method in ops:
            r = anon.request(method.upper(), url, json={})
            assert r.status_code == 401, (method, path, r.status_code)
            if method != "get":
                r = alice.client.request(method.upper(), url, json={})  # no X-CSRF-Token
                assert r.status_code == 403, (method, path, r.status_code)
            checked += 1
    assert checked >= 14
