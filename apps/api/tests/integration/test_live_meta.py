"""LIVE mode end to end with strict mocks of graph.facebook.com and R2 (tests/support/liveflow.py).

Nothing here talks to Meta or Cloudflare. Counts are read from the fake provider, not from our database.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from flipos_instagram.models import InstagramConnection, UploadAsset
from flipos_instagram.providers import publishing as pub
from flipos_instagram.providers import registry
from flipos_instagram.providers.base import ProviderError
from flipos_instagram.providers.simulated import SimulatedFacebookLoginAdapter
from flipos_instagram.settings import get_settings
from tests.support import dispatchflow as dfw
from tests.support import liveflow as lf
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf
from tests.support import publishflow as pf
from tests.support import schedflow as sf
from tests.support import simflow

DUE = pf.DUE


@pytest.fixture
def live(monkeypatch):
    v = lf.enable(monkeypatch)
    yield v
    lf.disable()
    assert v.meta.unexpected == []


@pytest.fixture
def connected_only(monkeypatch):
    v = lf.enable(monkeypatch, publishing=False)
    yield v
    lf.disable()


def _prepare(live) -> None:
    """Everything that may happen before the due time; the clock stops just short of it."""
    live.rig.set(DUE - timedelta(seconds=100))
    live.tick(10, step=6)
    assert live.meta.count("publish") == 0
    live.rig.set(DUE)


# =========================================================================================== connecting
def test_oauth_connects_the_chosen_account_and_stores_encrypted_tokens(world, session_for, connected_only, db, caplog):
    caplog.set_level(logging.DEBUG)
    live = connected_only
    s = session_for(world.email("alice"), world.password)
    cid = str(world.clients["a"].id)
    st = lf.to_selection(s, live, cid)
    by_name = {c["username"]: c for c in st["selection"]["candidates"]}
    assert by_name["acme_live"]["eligible"] and by_name["acme_live"]["capabilities"]["feed_image"]["allowed"]
    assert not by_name["other_live"]["capabilities"]["feed_image"]["allowed"]        # the Page task does not allow it
    r = simflow.select(s, cid, st, "acme_live")
    assert r.status_code == 200, r.text
    conn = r.json()["connection"]
    assert conn["environment"] == "live" and conn["simulated"] is False and conn["username"] == "acme_live"
    assert not conn["capabilities"]["story"]["allowed"]                              # not confirmed by the operator
    tables = db.execute(text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")).scalars()
    stored = "".join(str(db.execute(text(f'SELECT * FROM "{t}"')).all()) for t in list(tables))
    assert "v1.t1." in stored                                                        # encrypted envelopes exist
    for secret in ("EAAlonglived", "EAAshort", "EAApage1", lf.APP_SECRET):
        assert secret not in stored + caplog.text + r.text, secret


def test_oauth_rejects_forged_reused_and_expired_state(world, session_for, connected_only):
    live = connected_only
    s = session_for(world.email("alice"), world.password)
    cid = str(world.clients["a"].id)

    def go(sess, url):
        r = simflow.callback(sess, url)
        assert r.status_code == 303
        return r.headers["location"]

    auth = simflow.start(s, cid)["authorize_url"]
    assert go(s, lf.callback_url(live, auth, state="f" * 43)).endswith("reason=invalid_state")
    assert live.meta.count("token") == 0                                             # nothing was exchanged
    good = lf.callback_url(live, auth)
    assert go(s, good) == "/settings/instagram?result=choose"
    n = live.meta.count("token")
    assert "result=error" in go(s, good) and live.meta.count("token") == n           # used once, never again
    auth = simflow.start(s, cid)["authorize_url"]
    with dfw.get_sessionmaker()() as d:
        assert d.execute(text("UPDATE oauth_attempts SET expires_at = now() - interval '1 second' "
                              "WHERE status = 'PENDING'")).rowcount == 1
        d.commit()
    assert go(s, lf.callback_url(live, auth)).endswith("reason=expired")
    auth = simflow.start(s, cid)["authorize_url"]                                    # finished in someone else's session
    bob = session_for(world.email("bob"), world.password)
    assert "result=error" in go(bob, lf.callback_url(live, auth))
    assert live.meta.count("token") == n


def test_missing_permissions_foreign_app_and_wrong_secret_connect_nothing(world, session_for, connected_only, db):
    live = connected_only
    s = session_for(world.email("alice"), world.password)
    cid = str(world.clients["a"].id)

    def go():
        return simflow.callback(s, lf.callback_url(live, simflow.start(s, cid)["authorize_url"])).headers["location"]

    live.meta.scopes.remove("instagram_content_publish")
    assert go().endswith("reason=missing_permissions")
    live.meta.scopes, live.meta.app_id = list(lf.SCOPES), "999999"                    # a token of another app
    assert "result=error" in go()
    live.meta.app_id = lf.APP_ID
    live.adapter._app_secret = "wrong-secret-wrong-secret"
    assert go().endswith("reason=config")
    with pytest.raises(ProviderError):
        live.adapter.check_app()
    assert db.scalar(select(InstagramConnection.id).where(InstagramConnection.environment == "live")) is None


def test_revoked_token_needs_reconnect_and_one_timeout_does_not(world, session_for, connected_only, db):
    from flipos_instagram.services import connections as svc
    live = connected_only
    _s, cid, _dest = lf.connect(world, session_for, live)

    def health():
        db.expire_all()
        return svc.check_health(db, uuid.UUID(cid), None).status

    live.meta.fault["debug_token"] = "timeout_before"
    assert health() == "ok"
    live.meta.valid = False
    assert health() == "reconnect_required"


def test_live_mode_never_builds_the_simulator(connected_only, monkeypatch):
    registry.set_adapter_override(None)
    a = registry.get_adapter()
    assert a.environment == "live" and not isinstance(a, SimulatedFacebookLoginAdapter)
    pub.set_client_override(pub.simulated_client("http://meta-sim:8020", get_settings()))
    with pytest.raises(pub.PublishDisabled):
        pub.get_client()


# =========================================================================================== publishing
def _key(db, asset_id) -> str:
    return db.scalar(select(UploadAsset.storage_key).where(UploadAsset.id == uuid.UUID(str(asset_id))))


def test_feed_image_is_published_once_at_the_scheduled_time(world, session_for, live, db):
    d = lf.destination(world, session_for, live)
    pid = pf.schedule(d, "FEED_IMAGE", [d.asset], caption="live caption")["id"]
    _prepare(live)
    p = dfw.post(db, pid)
    assert p.publish_mode == "live" and p.status == "PREPARED"
    live.rig.set(DUE - timedelta(microseconds=1))
    live.tick(3)
    assert live.meta.count("publish") == 0
    live.rig.set(DUE)
    live.until(db, pid, {"PUBLISHED"})
    p = dfw.post(db, pid)
    (create,) = live.meta.calls("create")
    assert set(create) == {"image_url", "caption", "appsecret_proof"} and create["caption"] == "live caption"
    url = create["image_url"]
    assert url.startswith(f"https://{lf.R2_ACCOUNT}.r2.cloudflarestorage.com/{lf.BUCKET}/{_key(db, d.asset)}?")
    assert "X-Amz-Signature=" in url and "X-Amz-Expires=" in url
    (req,) = live.meta.calls("publish")
    assert set(req) == {"creation_id", "appsecret_proof"}
    assert p.provider_media_id == live.meta.media[0]["id"] and p.published_at >= p.scheduled_at
    full = dfw.get(d, pid)
    v = full["dispatch"]
    assert v["simulated"] is False and v["publish_mode"] == "live" and "simulat" not in v["label"].lower()
    assert v["permalink"] == live.meta.media[0]["permalink"] and v["tone"] == "success"
    assert "X-Amz-Signature" not in json.dumps(full)                                  # the media link is never shown
    for _ in range(4):
        live.tick(step=60)
        live.rig.watchdog()
    assert live.meta.count("publish") == 1 and live.meta.count("create") == 1


def test_carousel_order_and_reel(world, session_for, live, db):
    d = lf.destination(world, session_for, live)
    kids = [lf.upload(live, d.s, d.cid, fx.jpeg(1080, 1080, color=(10 + i * 50, 9, 9)), "image/jpeg", "CAROUSEL")
            ["asset"]["id"] for i in range(3)]
    order = [kids[2], kids[0], kids[1]]
    car = pf.schedule(d, "CAROUSEL", order, caption="ordered")["id"]
    vid = lf.upload(live, d.s, d.cid, fx.video(540, 960, 3.5), "video/mp4", "REEL")["asset"]["id"]
    reel = pf.schedule(d, "REEL", [vid], caption="reel")["id"]
    _prepare(live)
    for pid in (car, reel):
        live.until(db, pid, {"PUBLISHED"})
    creates = live.meta.calls("create")
    (parent,) = [c for c in creates if c.get("media_type") == "CAROUSEL"]
    sent = [live.meta.containers[c]["params"]["image_url"] for c in parent["children"].split(",")]
    assert [next(a for a in kids if _key(db, a) in u) for u in sent] == order
    (r,) = [c for c in creates if c.get("media_type") == "REELS"]
    assert set(r) == {"media_type", "video_url", "caption", "appsecret_proof"}
    assert live.meta.count("publish") == 2


def test_story_needs_the_operator_confirmation(world, session_for, live):
    d = lf.destination(world, session_for, live)
    x = mf.create_draft(d.s, d.cid, caption="", fmt="STORY", media=[d.asset]).json()
    r = sf.schedule(d.s, d.cid, x, d.dest, sf.when("2026-12-20", "12:45", "UTC"))
    assert r.status_code == 422 and "format_not_allowed_for_account" in r.text, r.text


@pytest.mark.parametrize("fault", ["timeout_after", "timeout_before", "status:500"])
def test_uncertain_publish_is_never_sent_again(world, session_for, live, db, fault):
    d = lf.destination(world, session_for, live)
    pid = pf.schedule(d, "FEED_IMAGE", [d.asset], caption="uncertain")["id"]
    _prepare(live)
    live.meta.fault["publish"] = fault
    live.tick(4)
    assert live.meta.count("publish") == 1
    for _ in range(12):
        live.tick(step=31)
        live.rig.watchdog()
    p = dfw.post(db, pid)
    assert live.meta.count("publish") == 1, p.status
    if fault == "timeout_before":                       # Meta never published it: a person decides, nothing is re-sent
        assert p.status == "UNKNOWN_PUBLISH" and live.meta.media == []
    else:                                               # read-only checks found exactly our post
        assert p.status == "PUBLISHED" and p.provider_media_id == live.meta.media[0]["id"], p.status


def test_recovered_id_is_refused_when_two_posts_could_be_ours(world, session_for, live, db):
    d = lf.destination(world, session_for, live)
    pid = pf.schedule(d, "FEED_IMAGE", [d.asset], caption="twin")["id"]
    _prepare(live)
    real = live.meta._do_publish

    def publish_and_a_manual_twin(*a):
        out = real(*a)
        live.meta.media.append({**live.meta.media[0], "id": "17900000000009999"})     # someone posted by hand
        return out
    live.meta._do_publish = publish_and_a_manual_twin
    live.meta.fault["publish"] = "timeout_after"
    live.tick(4)
    live.tick(12, step=31)
    p = dfw.post(db, pid)
    assert p.status == "PUBLISHED_ID_PENDING" and p.provider_media_id is None and live.meta.count("publish") == 1


def test_exhausted_quota_and_a_removed_approval_send_nothing(world, session_for, live, db, monkeypatch):
    d = lf.destination(world, session_for, live)
    pid = pf.schedule(d, "FEED_IMAGE", [d.asset])["id"]
    _prepare(live)
    live.meta.quota_usage = live.meta.quota_total
    live.tick(4)
    assert live.meta.count("quota") >= 1 and live.meta.count("publish") == 0
    live.meta.quota_usage = 0
    monkeypatch.setattr(get_settings(), "live_approved_account_ids_raw", "17841499999999999")
    live.tick(6, step=31)
    assert live.meta.count("publish") == 0
    p = dfw.post(db, pid)
    assert p.status == "NEEDS_REVIEW", (p.status, p.publish_reason, p.dispatch_reason)
    assert dfw.get(d, pid)["dispatch"]["reason"] == "destination_not_approved"


def test_switching_live_publishing_off_stops_everything(world, session_for, live, db, monkeypatch):
    d = lf.destination(world, session_for, live)
    pid = pf.schedule(d, "FEED_IMAGE", [d.asset])["id"]
    _prepare(live)
    monkeypatch.setattr(get_settings(), "live_publishing_enabled", False)
    live.tick(4)
    assert live.meta.count("publish") == 0 and dfw.post(db, pid).status != "PUBLISHED"


def test_revoked_token_while_publishing_blocks_and_does_not_send(world, session_for, live, db):
    d = lf.destination(world, session_for, live)
    pid = pf.schedule(d, "FEED_IMAGE", [d.asset])["id"]
    live.meta.fault["create"] = "graph:190"
    live.rig.set(DUE - timedelta(seconds=100))
    live.tick(4)
    assert dfw.post(db, pid).status == "BLOCKED_AUTH" and live.meta.count("publish") == 0


# =========================================================================================== R2 delivery
def test_r2_upload_rules_and_tenant_paths(world, session_for, live):
    s, cid, _ = lf.connect(world, session_for, live)
    data = fx.jpeg(1080, 1080)
    put = mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()["put"]
    with live.bucket.http() as http:
        assert http.put(put["url"], content=data, headers={"Content-Type": "text/html"}).status_code == 403
        assert http.put(put["url"], content=data + b"x", headers=put["headers"]).status_code == 403
        assert http.put(put["url"] + "0", content=data, headers=put["headers"]).status_code == 403
        assert http.get(put["url"]).status_code == 403
    assert live.bucket.objects == {}
    up = lf.upload(live, s, cid, data, "image/jpeg", "FEED_IMAGE")
    keys = list(live.bucket.objects)
    assert up["status"] == "READY" and keys and all(k.split("/")[1] == cid for k in keys)
    carol = session_for(world.email("carol"), world.password)
    for c in (cid, world.clients["b"].id):
        assert carol.client.get(f"/api/clients/{c}/assets/{up['asset']['id']}/preview").status_code == 404


def test_live_delivery_checks_the_exact_object(world, session_for, live, db, monkeypatch):
    from flipos_instagram.media import clock as mclock
    from flipos_instagram.media import delivery
    from flipos_instagram.media import storage as st
    d = lf.destination(world, session_for, live)
    store = st.get_storage()
    g = delivery.issue_live(db, store, client_id=uuid.UUID(d.cid), asset_id=uuid.UUID(d.asset))

    def code(grant):
        with live.bucket.http() as http, pytest.raises(delivery.DeliveryError) as e:
            delivery.verify_live(grant, http, store)
        return e.value.code

    def other(**kw):
        return delivery.DeliveryGrant(**{**g.__dict__, **kw})

    with live.bucket.http() as http:
        assert delivery.verify_live(g, http, store)["range_ok"]
    with pytest.raises(delivery.DeliveryError):                                       # another client's asset
        delivery.issue_live(db, store, client_id=world.clients["b"].id, asset_id=uuid.UUID(d.asset))
    assert code(other(url="https://evil.example/x?y")) == "delivery_origin_unapproved"
    assert code(other(url=g.url.split("?")[0])) == "delivery_access_denied"
    data, ctype = live.bucket.objects[g.storage_key]
    live.bucket.objects[g.storage_key] = (data + b"x", ctype)
    assert code(g) == "delivery_bytes_mismatch"
    live.bucket.objects[g.storage_key] = (data, "text/html")
    assert code(g) == "delivery_wrong_type"
    live.bucket.objects[g.storage_key] = (data, ctype)
    later = mclock.now() + timedelta(days=1)
    monkeypatch.setattr(mclock, "now", lambda: later)
    assert code(g) == "delivery_expired"
    with live.bucket.http() as http:
        assert http.get(g.url).status_code == 403                                     # the bucket refuses it as well


def test_r2_check_cors_and_meta_check_commands(live, capsys, monkeypatch):
    from flipos_instagram import configcheck
    from flipos_instagram.media import storage as st
    with live.bucket.http() as http:
        assert configcheck.r2_check(http=http, storage=st.get_storage()) == 0
    assert live.bucket.objects == {}
    assert configcheck.r2_cors(False) == 0 and live.bucket.cors is None
    assert configcheck.r2_cors(True) == 0
    assert live.bucket.cors == {"CORSRules": [{"AllowedOrigins": ["http://localhost:3000"], "AllowedMethods": ["PUT"],
                                               "AllowedHeaders": ["Content-Type"], "ExposeHeaders": ["ETag"],
                                               "MaxAgeSeconds": 3600}]}
    assert configcheck.meta_check() == 0
    live.adapter._app_secret = "wrong-secret-wrong-secret"
    assert configcheck.meta_check() == 1
    monkeypatch.setattr(st.R2Storage, "delete", lambda self, key: None)               # a key that may not delete
    with live.bucket.http() as http:
        assert configcheck.r2_check(http=http, storage=st.get_storage()) == 1
    out = capsys.readouterr().out
    assert "FAILED" in out and "synthetic" not in out and "X-Amz" not in out


# =========================================================================================== native audio
CHOICE = {"mode": "instagram", "audio_id": "5550001", "title": "Synthetic Song", "artist": "Test Artist",
          "audio_volume": 60, "video_volume": 20}


def _with_audio(d, fmt, media):
    x = mf.create_draft(d.s, d.cid, caption="song", fmt=fmt, media=media).json()
    return d.s.client.patch(f"/api/clients/{d.cid}/drafts/{x['id']}", headers=d.s.h(), json={
        "caption": "song", "expected_revision": x["revision"], "audio": CHOICE})


def test_native_audio_is_gated_and_attached(world, session_for, live, monkeypatch):
    d = lf.destination(world, session_for, live)
    base = f"/api/clients/{d.cid}/audio"
    caps = d.s.client.get(f"{base}/capabilities").json()
    assert caps["instagram_available"] is False and caps["instagram_unavailable_reason"]
    assert d.s.client.get(f"{base}/instagram?q=x").status_code == 409 and live.meta.count("audio_search") == 0
    vid = lf.upload(live, d.s, d.cid, fx.video(540, 960, 3.5), "video/mp4", "REEL")["asset"]["id"]
    assert _with_audio(d, "REEL", [vid]).status_code == 422                           # not available: cannot be saved
    monkeypatch.setattr(get_settings(), "instagram_native_audio_enabled", True)
    assert d.s.client.get(f"{base}/capabilities").json()["instagram_available"] is True
    items = d.s.client.get(f"{base}/instagram?q=song").json()["items"]
    assert [(i["audio_id"], i["title"], i["artist"]) for i in items] == [("5550001", "Synthetic Song", "Test Artist")]
    assert _with_audio(d, "FEED_IMAGE", [d.asset]).status_code == 422                 # Reels only
    r = _with_audio(d, "REEL", [vid])
    assert r.status_code == 200 and r.json()["audio"]["audio_id"] == "5550001", r.text
    r = sf.schedule(d.s, d.cid, r.json(), d.dest, sf.when("2026-12-20", "12:30", "UTC"))
    assert r.status_code == 200, r.text
    _prepare(live)
    (c,) = live.meta.calls("create")
    assert json.loads(c["audio_configuration"]) == {"audio_id": "5550001", "audio_volume": 60, "video_volume": 20}
    assert live.meta.count("audio") == 1                                              # availability read just before


def test_native_audio_that_disappeared_holds_the_post(world, session_for, live, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "instagram_native_audio_enabled", True)
    d = lf.destination(world, session_for, live)
    vid = lf.upload(live, d.s, d.cid, fx.video(540, 960, 3.5), "video/mp4", "REEL")["asset"]["id"]
    x = _with_audio(d, "REEL", [vid]).json()
    assert sf.schedule(d.s, d.cid, x, d.dest, sf.when("2026-12-20", "12:30", "UTC")).status_code == 200
    live.meta.audio_gone = True
    live.rig.set(DUE - timedelta(seconds=100))
    live.tick(5)
    p = dfw.post(db, x["id"])
    assert p.status == "NEEDS_REVIEW" and live.meta.count("create") == 0, (p.status, p.publish_reason)
