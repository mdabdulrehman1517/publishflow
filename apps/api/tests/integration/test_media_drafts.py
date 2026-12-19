"""Prompt 3: attaching verified media to drafts (ordered, revisioned, client-scoped)."""

from __future__ import annotations

import threading
import uuid

from sqlalchemy import delete, select

from flipos_instagram.db import get_sessionmaker
from flipos_instagram.models import MediaUpload, Membership, PostMediaItem, PostRevision, ScheduledPost
from tests.support import factories, netguard
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf


def _cid(world, k="a"):
    return str(world.clients[k].id)


def _positions(post_id, revision_no):
    with get_sessionmaker()() as db:
        rev = db.scalar(select(PostRevision).where(PostRevision.post_id == post_id,
                                                   PostRevision.revision_no == revision_no))
        return [str(i.asset_id) for i in db.scalars(select(PostMediaItem).where(
            PostMediaItem.revision_id == rev.id).order_by(PostMediaItem.position))]


def test_carousel_create_reorder_and_reload(world, session_for, make_client):
    # Demo: JPEG + short video, reorder, save, reload in a new session; the draft stays DRAFT.
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    img = mf.asset_id(s, cid, fx.jpeg(1080, 1080), "image/jpeg")
    vid = mf.asset_id(s, cid, fx.video(720, 720, 3.2), "video/mp4")
    r = mf.create_draft(s, cid, caption="carousel", fmt="CAROUSEL", media=[img, vid])
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["format"] == "CAROUSEL" and [m["asset_id"] for m in d["media"]] == [img, vid]
    assert [m["position"] for m in d["media"]] == [1, 2] and d["media_check"]["state"] == "complete"

    u = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s.h(),
                       json={"caption": "carousel", "expected_revision": 1, "media": [vid, img]})
    assert u.status_code == 200, u.text
    assert u.json()["revision"] == 2 and [m["asset_id"] for m in u.json()["media"]] == [vid, img]
    assert u.json()["status"] == "DRAFT"
    assert _positions(d["id"], 1) == [img, vid] and _positions(d["id"], 2) == [vid, img]  # history kept

    cap = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s.h(),
                         json={"caption": "new words", "expected_revision": 2})  # media omitted = kept
    assert [m["asset_id"] for m in cap.json()["media"]] == [vid, img] and cap.json()["format"] == "CAROUSEL"

    s2 = session_for(world.email("bob"), world.password)  # "reload": new login, new client
    again = s2.client.get(f"/api/clients/{cid}/drafts/{d['id']}").json()
    assert again["revision"] == 3 and [m["asset_id"] for m in again["media"]] == [vid, img]
    assert s2.client.get(f"/api/clients/{cid}/assets/{vid}/preview").status_code == 200

    det = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s.h(),
                         json={"caption": "new words", "expected_revision": 3, "media": []})
    assert det.json()["media"] == [] and det.json()["media_check"]["state"] == "incomplete"


def test_caption_only_drafts_still_work(world, session_for):
    # Existing behaviour: no media, no format, no Instagram destination.
    s = session_for(world.email("bob"), world.password)
    r = s.create_draft(_cid(world), "just words")
    assert r.status_code == 201
    d = r.json()
    assert d["media"] == [] and d["format"] is None and d["media_check"]["state"] == "none"
    assert d["target_connection_id"] is None
    u = s.client.patch(f"/api/clients/{_cid(world)}/drafts/{d['id']}", headers=s.h(),
                       json={"caption": "more words", "expected_revision": 1})
    assert u.status_code == 200 and u.json()["media"] == []


def test_incomplete_is_savable_but_invalid_is_refused_without_changes(world, session_for):
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    img = mf.asset_id(s, cid, fx.jpeg(1080, 1080), "image/jpeg")
    vid = mf.asset_id(s, cid, fx.video(540, 960, 3.5), "video/mp4", "REEL")
    one = mf.create_draft(s, cid, fmt="CAROUSEL", media=[img])
    assert one.status_code == 201 and one.json()["media_check"]["state"] == "incomplete"
    check = one.json()["media_check"]
    assert check["issues"] == [] and [n["code"] for n in check["notes"]] == ["needs_more_items"]

    bad = mf.create_draft(s, cid, fmt="FEED_IMAGE", media=[vid])
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "media_invalid"
    fields = bad.json()["error"]["fields"]
    assert fields and all(f["message"] for f in fields)  # field-level reason with a suggestion

    d = one.json()
    keep = s.client.patch(f"/api/clients/{cid}/drafts/{d['id']}", headers=s.h(),
                          json={"caption": "x", "expected_revision": 1, "format": "REEL", "media": [img]})
    assert keep.status_code == 422
    same = s.client.get(f"/api/clients/{cid}/drafts/{d['id']}").json()
    assert same["revision"] == 1 and same["format"] == "CAROUSEL" and same["caption"] == "hello"

    with get_sessionmaker()() as db:
        assert db.scalar(select(ScheduledPost.status).where(ScheduledPost.id == d["id"])) == "DRAFT"


def test_cross_client_media_is_invisible(world, session_for, db):
    # T3-11 and T1-10 recheck with REAL foreign asset IDs: status, complete, cancel, attach, preview, range.
    a = session_for(world.email("bob"), world.password)
    b = session_for(world.email("carol"), world.password)
    ca, cb = _cid(world, "a"), _cid(world, "b")
    data = fx.jpeg(1080, 1080)
    up = mf.start(a, ca, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()
    asset_a = mf.asset_id(a, ca, data, "image/jpeg")
    uid = up["upload_id"]
    for path in (f"/api/clients/{cb}/media/uploads/{uid}", f"/api/clients/{ca}/media/uploads/{uid}"):
        assert b.client.get(path).status_code == 404
        assert b.client.post(path + "/complete", headers=b.h()).status_code == 404
        assert b.client.post(path + "/cancel", headers=b.h()).status_code == 404
    for cid in (cb, ca):
        assert b.client.get(f"/api/clients/{cid}/assets/{asset_a}").status_code == 404
        assert b.client.get(f"/api/clients/{cid}/assets/{asset_a}/preview").status_code == 404
        assert b.client.get(f"/api/clients/{cid}/assets/{asset_a}/preview",
                            headers={"Range": "bytes=0-9"}).status_code == 404
    foreign = mf.create_draft(b, cb, fmt="FEED_IMAGE", media=[asset_a])
    unknown = mf.create_draft(b, cb, fmt="FEED_IMAGE", media=[str(uuid.uuid4())])
    assert foreign.status_code == unknown.status_code == 422
    assert foreign.json()["error"]["fields"][0]["code"] == unknown.json()["error"]["fields"][0]["code"] \
        == "asset_unavailable"  # foreign looks exactly like unknown

    # T3-04: a remote URL or a storage key instead of an asset id is refused without any fetch.
    blocked_before = list(netguard.blocked)
    for bad in ("https://cdn.example.net/a.jpg", f"assets/{ca}/{asset_a}.jpg", "../../etc/passwd"):
        r = mf.create_draft(b, cb, fmt="FEED_IMAGE", media=[bad])
        assert r.status_code == 422, r.text
    assert netguard.blocked == blocked_before  # no lookup was even attempted

    dup = mf.create_draft(a, ca, fmt="CAROUSEL", media=[asset_a, asset_a])
    assert dup.status_code == 422 and dup.json()["error"]["fields"][0]["code"] == "duplicate_asset"
    legacy = factories.add_asset(db, world.clients["a"])  # pre-0003 row without verified metadata
    db.commit()
    nv = mf.create_draft(a, ca, fmt="FEED_IMAGE", media=[str(legacy.id)])
    assert nv.status_code == 422 and nv.json()["error"]["fields"][0]["code"] == "asset_not_ready"
    with get_sessionmaker()() as chk:
        assert chk.scalar(select(ScheduledPost.id)) is None  # nothing partially written


def test_idempotent_create_includes_format_and_asset_order(world, session_for):
    # T3-13
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    img = mf.asset_id(s, cid, fx.jpeg(1080, 1080), "image/jpeg")
    vid = mf.asset_id(s, cid, fx.video(720, 720, 3.2), "video/mp4")
    first = mf.create_draft(s, cid, fmt="CAROUSEL", media=[img, vid], key="k-media-1")
    again = mf.create_draft(s, cid, fmt="CAROUSEL", media=[img, vid], key="k-media-1")
    assert first.status_code == again.status_code == 201 and first.json()["id"] == again.json()["id"]
    swapped = mf.create_draft(s, cid, fmt="CAROUSEL", media=[vid, img], key="k-media-1")
    assert swapped.status_code == 409 and swapped.json()["error"]["code"] == "idempotency_key_reused"
    other_fmt = mf.create_draft(s, cid, fmt="REEL", media=[img, vid], key="k-media-1")
    assert other_fmt.status_code == 409
    with get_sessionmaker()() as db:
        assert len(db.scalars(select(ScheduledPost)).all()) == 1


def test_concurrent_media_edits_one_wins(world, session_for):
    # T1-08 (asset half): two tabs change media from the same revision -> exactly one 200, one 409.
    s = session_for(world.email("bob"), world.password)
    t = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    img = mf.asset_id(s, cid, fx.jpeg(1080, 1080), "image/jpeg")
    vid = mf.asset_id(s, cid, fx.video(720, 720, 3.2), "video/mp4")
    d = mf.create_draft(s, cid, fmt="CAROUSEL", media=[img, vid]).json()
    url = f"/api/clients/{cid}/drafts/{d['id']}"
    out: dict = {}
    barrier = threading.Barrier(2)

    def edit(name, sess, media):
        barrier.wait()
        out[name] = sess.client.patch(url, headers=sess.h(), json={"caption": "c", "expected_revision": 1,
                                                                    "media": media})

    th = [threading.Thread(target=edit, args=("x", s, [vid, img])),
          threading.Thread(target=edit, args=("y", t, [img]))]
    [x.start() for x in th]
    [x.join() for x in th]
    assert sorted(r.status_code for r in out.values()) == [200, 409]
    winner = next(r for r in out.values() if r.status_code == 200).json()
    final = s.client.get(url).json()
    assert final["revision"] == 2 and final["media"] == winner["media"]


def test_client_switch_during_slow_upload(world, session_for, db):
    # T3-15: the same person is a member of both clients. An Acme upload in flight while the editor
    # switches to Birch can never land in Birch: every request is bound to the client in its path.
    factories.add_member(db, world.users["bob"], world.clients["b"], "editor")
    db.commit()
    s = session_for(world.email("bob"), world.password)
    ca, cb = _cid(world, "a"), _cid(world, "b")
    data = fx.jpeg(1080, 1080)
    up = mf.start(s, ca, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()
    # ... user switches to Birch; the slow transfer and the completion still use Acme's capability/path.
    assert s.client.get(f"/api/clients/{cb}/media/uploads/{up['upload_id']}").status_code == 404
    assert mf.complete(s, cb, up["upload_id"]).status_code == 404
    from fastapi.testclient import TestClient
    assert mf.put(TestClient(s.client.app, base_url="http://localhost:3000"), up["put"], data).status_code == 200
    assert mf.complete(s, ca, up["upload_id"]).json()["status"] == "RECEIVED"
    mf.drain()
    aid = mf.status(s, ca, up["upload_id"]).json()["asset"]["id"]
    assert mf.create_draft(s, cb, fmt="FEED_IMAGE", media=[aid]).status_code == 422
    assert s.client.get(f"/api/clients/{cb}/assets/{aid}/preview").status_code == 404
    assert mf.create_draft(s, ca, fmt="FEED_IMAGE", media=[aid]).status_code == 201


def test_permissions_are_rechecked_after_issue_and_before_attach(world, session_for, db):
    # T3-11 (second half): the upload was issued while bob was a member; the membership is then removed.
    # Status, completion and attachment are refused and disclose nothing; the bytes are never attached.
    s = session_for(world.email("bob"), world.password)
    ca = _cid(world, "a")
    data = fx.jpeg(1080, 1080)
    ready = mf.asset_id(s, ca, data, "image/jpeg")
    up = mf.start(s, ca, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()
    from fastapi.testclient import TestClient
    assert mf.put(TestClient(s.client.app, base_url="http://localhost:3000"), up["put"], data).status_code == 200
    db.execute(delete(Membership).where(Membership.user_id == world.users["bob"].id,
                                        Membership.client_id == world.clients["a"].id))
    db.commit()
    assert mf.status(s, ca, up["upload_id"]).status_code in (403, 404)
    assert mf.complete(s, ca, up["upload_id"]).status_code in (403, 404)
    assert mf.create_draft(s, ca, fmt="FEED_IMAGE", media=[ready]).status_code in (403, 404)
    assert s.client.get(f"/api/clients/{ca}/assets/{ready}/preview").status_code in (403, 404)
    with get_sessionmaker()() as chk:
        assert chk.scalar(select(MediaUpload.status).where(MediaUpload.id == up["upload_id"])) == "ISSUED"
        assert chk.scalar(select(PostMediaItem.id).where(PostMediaItem.asset_id == ready)) is None
