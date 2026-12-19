"""Prompt 3: upload, verify and preview through the real routes and the in-process worker."""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient
from sqlalchemy import select

from flipos_instagram.db import get_sessionmaker
from flipos_instagram.models import MediaUpload, ScheduledPost, UploadAsset
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf


def _cid(world, k="a"):
    return str(world.clients[k].id)


def test_jpeg_upload_verifies_and_preview_serves_exact_bytes(world, session_for):
    # Demo: JPEG upload, verification and exact-byte preview
    s = session_for(world.email("bob"), world.password)
    cid, data = _cid(world), fx.jpeg(1080, 1350)
    r = mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE", filename="C:\\x\\cup.jpg")
    assert r.status_code == 201, r.text
    up = r.json()
    assert up["status"] == "ISSUED" and up["filename"] == "cup.jpg" and up["put"]["max_bytes"] == len(data)
    assert "/data/" not in r.text and "staging/" not in r.text  # no internal paths or keys

    assert mf.put(TestClient(s.client.app, base_url="http://localhost:3000"), up["put"], data).status_code == 200
    st = mf.status(s, cid, up["upload_id"]).json()
    assert st["status"] == "ISSUED" and st["asset"] is None  # bytes arrived, nothing verified yet

    c = mf.complete(s, cid, up["upload_id"]).json()
    assert c["status"] == "RECEIVED" and c["asset"] is None  # 100% transferred is NOT ready
    assert mf.drain() == ["ready"]
    done = mf.status(s, cid, up["upload_id"]).json()
    a = done["asset"]
    assert done["status"] == "READY" and a["sha256"] == hashlib.sha256(data).hexdigest()
    assert (a["width"], a["height"], a["rotation"], a["kind"]) == (1080, 1350, 0, "IMAGE")
    assert a["byte_size"] == len(data) and a["converted_from"] is None and a["profile_version"]
    assert a["compatibility"]["FEED_IMAGE"] == [] and a["compatibility"]["REEL"]  # reels need video
    assert "storage_key" not in done["asset"] and "snapshots/" not in str(done)

    pv = s.client.get(f"/api/clients/{cid}/assets/{a['id']}/preview")
    assert pv.status_code == 200 and pv.content == data
    assert pv.headers["cache-control"].startswith("private") and pv.headers["x-content-type-options"] == "nosniff"
    rg = s.client.get(f"/api/clients/{cid}/assets/{a['id']}/preview", headers={"Range": "bytes=10-109"})
    assert rg.status_code == 206 and rg.content == data[10:110]
    assert rg.headers["content-range"] == f"bytes 10-109/{len(data)}"
    bad = s.client.get(f"/api/clients/{cid}/assets/{a['id']}/preview", headers={"Range": f"bytes={len(data)}-"})
    assert bad.status_code == 416

    meta = s.client.get(f"/api/clients/{cid}/assets/{a['id']}")
    assert meta.status_code == 200 and meta.json()["sha256"] == a["sha256"]


def test_declared_png_is_converted_to_jpeg_visibly(world, session_for):
    # User request: a PNG upload becomes a JPEG asset, explicitly and visibly (never silently).
    s = session_for(world.email("bob"), world.password)
    cid, data = _cid(world), fx.png(1200, 1200, alpha=True)
    out = mf.upload(s, cid, data, "image/png", "FEED_IMAGE", filename="logo.png")
    assert out["status"] == "READY", out
    a = out["asset"]
    assert a["content_type"] == "image/jpeg" and a["converted_from"] == "image/png"
    assert "converted_png_to_jpeg" in a["notes"] and "transparency_flattened_white" in a["notes"]
    assert (a["width"], a["height"]) == (1200, 1200) and a["sha256"] != hashlib.sha256(data).hexdigest()
    body = s.client.get(f"/api/clients/{cid}/assets/{a['id']}/preview").content
    assert body[:3] == b"\xff\xd8\xff" and hashlib.sha256(body).hexdigest() == a["sha256"]
    with get_sessionmaker()() as db:
        row = db.get(UploadAsset, a["id"])
        assert row.source_sha256 == hashlib.sha256(data).hexdigest() and row.storage_key.endswith(".jpg")


def test_renamed_png_is_rejected_with_useful_error_and_draft_intact(world, session_for):
    # T3-01 / demo: PNG bytes declared as JPEG ("photo.jpg"). Explained, never converted silently.
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    draft = mf.create_draft(s, cid, caption="keep me").json()
    out = mf.upload(s, cid, fx.png(800, 800), "image/jpeg", "FEED_IMAGE", filename="photo.jpg")
    assert out["status"] == "REJECTED" and out["asset"] is None
    err = out["error"]
    assert err["code"] == "type_mismatch" and "PNG" in err["message"]
    assert ".png" in err["remedy"] and "converted to JPEG" in err["remedy"]
    again = s.client.get(f"/api/clients/{cid}/drafts/{draft['id']}").json()
    assert again["caption"] == "keep me" and again["revision"] == 1 and again["media"] == []
    with get_sessionmaker()() as db:
        assert db.scalar(select(UploadAsset.id)) is None  # nothing promoted
        up = db.scalar(select(MediaUpload))
        assert up.quota_released_at is not None and up.status == "REJECTED"


def test_boundary_images(world, session_for):
    # T3-02: empty, truncated, extreme pixel count; T3-09: EXIF orientation
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    z = mf.start(s, cid, size=0, content_type="image/jpeg", purpose="FEED_IMAGE")
    assert z.status_code == 422 and z.json()["error"]["fields"][0]["code"] == "empty_file"

    t = mf.upload(s, cid, fx.truncated(fx.jpeg(1600, 1600), 0.4), "image/jpeg", "FEED_IMAGE")
    assert t["status"] == "REJECTED" and t["error"]["code"] == "image_corrupt"

    h = mf.upload(s, cid, fx.huge_png(), "image/png", "FEED_IMAGE")
    assert h["status"] == "REJECTED" and h["error"]["code"] == "dimensions_too_large"

    o = mf.upload(s, cid, fx.jpeg(1200, 900, orientation=6), "image/jpeg", "FEED_IMAGE")
    assert o["status"] == "READY", o
    assert (o["asset"]["width"], o["asset"]["height"], o["asset"]["rotation"]) == (900, 1200, 90)

    big = mf.start(s, cid, size=9 * 1024 * 1024, content_type="image/jpeg", purpose="FEED_IMAGE")
    assert big.status_code == 422 and big.json()["error"]["code"] == "too_large"
    gif = mf.start(s, cid, size=10, content_type="image/gif", purpose="FEED_IMAGE")
    assert gif.status_code == 422 and gif.json()["error"]["code"] == "unsupported_type"


def test_videos_verify_including_rotation_and_integrity_failure(world, session_for):
    # Demo video; T3-02 (truncated video fails the integrity check); T3-09 (rotated vertical video)
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    v = mf.upload(s, cid, fx.video(540, 960, 3.5), "video/mp4", "REEL", filename="clip.mp4")
    assert v["status"] == "READY", v
    a = v["asset"]
    assert (a["kind"], a["width"], a["height"]) == ("VIDEO", 540, 960)
    assert 3400 <= a["duration_ms"] <= 3700 and a["video_codec"] == "h264" and a["audio_codec"] == "aac"
    assert a["frame_rate_milli"] == 30000 and a["compatibility"]["REEL"] == []

    r = mf.upload(s, cid, fx.video(960, 540, 3.5, display_rotation=90), "video/mp4", "REEL")
    assert r["status"] == "READY", r
    assert (r["asset"]["width"], r["asset"]["height"]) == (540, 960) and r["asset"]["rotation"] in (90, 270)

    bad = mf.upload(s, cid, fx.truncated_video(), "video/mp4", "REEL")
    assert bad["status"] == "REJECTED" and bad["error"]["code"] == "video_corrupt", bad

    mism = mf.upload(s, cid, fx.jpeg(), "video/mp4", "REEL")
    assert mism["status"] == "REJECTED" and mism["error"]["code"] == "type_mismatch"


def test_probe_timeout_rejects_safely_and_the_worker_stays_usable(world, session_for, monkeypatch):
    # T3-02 (probe timeout): a parse that outlives the wall-clock limit is killed and reported; the next
    # job on the same worker still verifies normally.
    from flipos_instagram.settings import get_settings

    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    monkeypatch.setattr(get_settings(), "media_probe_timeout_seconds", 0.001)
    slow = mf.upload(s, cid, fx.video(540, 960, 3.5), "video/mp4", "REEL")
    assert slow["status"] == "REJECTED" and slow["error"]["code"] == "processing_timeout", slow
    monkeypatch.undo()
    ok = mf.upload(s, cid, fx.jpeg(1080, 1080), "image/jpeg", "FEED_IMAGE")
    assert ok["status"] == "READY", ok


def test_capability_put_is_narrow(world, session_for, monkeypatch):
    # T3-01 (excess bytes: 413), T3-03 (reuse after validation), T3-07 (expired PUT). The signed PUT
    # names one object, declared type, declared size and expiry, and is refused once completed.
    s = session_for(world.email("bob"), world.password)
    cid, data = _cid(world), fx.jpeg(1080, 1080)
    anon = TestClient(s.client.app, base_url="http://localhost:3000")
    up = mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()
    url = up["put"]["url"]
    sig = up["put"]["headers"]["X-Upload-Signature"]
    assert "sig" not in url and sig not in url  # the capability is never part of the URL (logs print URLs)
    assert mf.put(anon, up["put"], data, **{"X-Upload-Signature": "A" + sig}).status_code == 403
    no_headers = {"url": url, "headers": {"Content-Type": "image/jpeg"}}
    assert mf.put(anon, no_headers, data).status_code == 403
    in_query = {"url": url + f"?exp={up['put']['headers']['X-Upload-Expires']}&sig={sig}",
                "headers": {"Content-Type": "image/jpeg"}}
    assert mf.put(anon, in_query, data).status_code == 403  # query capabilities are not accepted
    assert mf.put(anon, up["put"], data, **{"Content-Type": "image/png"}).status_code == 403
    assert mf.put(anon, up["put"], data + b"x").status_code == 413
    other = mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()
    swapped = dict(up["put"], url=url.replace(up["upload_id"], other["upload_id"]))
    assert mf.put(anon, swapped, data).status_code == 403  # a capability names exactly one upload

    assert mf.put(anon, up["put"], data).status_code == 200
    assert mf.complete(s, cid, up["upload_id"]).json()["status"] == "RECEIVED"
    late = mf.put(anon, up["put"], fx.jpeg(1080, 1080, color=(0, 0, 0))[: len(data)].ljust(len(data), b"\0"))
    assert late.status_code == 409 and late.json()["error"]["code"] == "upload_not_open"
    mf.drain()
    a = mf.status(s, cid, up["upload_id"]).json()["asset"]
    assert a["sha256"] == hashlib.sha256(data).hexdigest()  # accepted bytes never change

    from datetime import timedelta

    from flipos_instagram.media import clock

    real = clock.now
    monkeypatch.setattr(clock, "now", lambda: real() + timedelta(hours=1))
    exp = mf.put(anon, other["put"], data)
    assert exp.status_code == 403 and exp.json()["error"]["code"] == "upload_expired"


def test_incomplete_transfer_reports_received_bytes_and_retry_issues_new_generation(world, session_for):
    s = session_for(world.email("bob"), world.password)
    cid, data = _cid(world), fx.jpeg(1080, 1080)
    up = mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()
    c = mf.complete(s, cid, up["upload_id"])
    assert c.status_code == 409 and c.json()["error"]["code"] == "upload_incomplete"
    assert c.json()["error"]["details"]["received_bytes"] == 0
    r = s.client.post(f"/api/clients/{cid}/media/uploads/{up['upload_id']}/retry", headers=s.h())
    assert r.status_code == 201 and r.json()["generation"] == 2 and r.json()["replaces_upload_id"] == up["upload_id"]
    assert mf.status(s, cid, up["upload_id"]).json()["status"] == "CANCELLED"
    new = r.json()
    assert mf.put(TestClient(s.client.app, base_url="http://localhost:3000"), new["put"], data).status_code == 200
    assert mf.complete(s, cid, new["upload_id"]).json()["status"] == "RECEIVED"
    mf.drain()
    assert mf.status(s, cid, new["upload_id"]).json()["status"] == "READY"
    cancel = s.client.post(f"/api/clients/{cid}/media/uploads/{new['upload_id']}/cancel", headers=s.h())
    assert cancel.json()["status"] == "READY"  # a verified asset is not cancelled by a late click


def test_viewer_cannot_upload_and_capabilities_are_safe(world, session_for):
    v = session_for(world.email("dave"), world.password)  # viewer
    cid = _cid(world)
    r = mf.start(v, cid, size=10, content_type="image/jpeg", purpose="FEED_IMAGE")
    assert r.status_code == 403
    cap = v.client.get(f"/api/clients/{cid}/media/capabilities")
    assert cap.status_code == 200
    body = cap.json()
    assert body["live_publishing_enabled"] is False and body["uploads_enabled"] is True
    assert body["formats"]["CAROUSEL"]["max_items"] == 10 and body["formats"]["REEL"]["accepts"] == ["VIDEO"]
    assert "signing" not in cap.text.lower() and "/data" not in cap.text
    with get_sessionmaker()() as db:
        assert db.scalar(select(ScheduledPost.id)) is None
