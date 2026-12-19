"""Prompt 3: completion races, worker crashes and stale workers, quota, storage full, cleanup vs attach."""

from __future__ import annotations

import errno
import threading
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from flipos_instagram.db import get_sessionmaker
from flipos_instagram.media import cleanup, worker
from flipos_instagram.media import storage as st
from flipos_instagram.media.uploads import lock_client
from flipos_instagram.models import (
    MediaJob,
    MediaUpload,
    PostMediaItem,
    PostRevision,
    PublishAuditLog,
    ScheduledPost,
    UploadAsset,
)
from flipos_instagram.settings import get_settings
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf


def _cid(world, k="a"):
    return str(world.clients[k].id)


def _anon(s):
    return TestClient(s.client.app, base_url="http://localhost:3000")


def _root() -> Path:
    return Path(get_settings().media_root)


def _files(prefix: str) -> list[Path]:
    base = _root() / prefix
    return [p for p in base.rglob("*") if p.is_file()] if base.exists() else []


def test_concurrent_completions_and_worker_crash_yield_one_asset(world, session_for):
    # T3-12
    s = session_for(world.email("bob"), world.password)
    cid, data = _cid(world), fx.jpeg(1080, 1080)
    up = mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()
    assert mf.put(_anon(s), up["put"], data).status_code == 200

    barrier, results = threading.Barrier(5), []

    def go():
        barrier.wait()
        results.append(mf.complete(s, cid, up["upload_id"]))

    th = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in th]
    [t.join() for t in th]
    assert {r.status_code for r in results} == {200}
    assert {r.json()["status"] for r in results} == {"RECEIVED"}  # all converge on the same snapshot
    assert len(_files("snapshots")) == 1  # losers removed their copies
    with get_sessionmaker()() as db:
        assert db.scalar(select(func.count()).select_from(MediaJob)) == 1

    # Worker 1 claims, then "crashes" (never finalizes). Its lease expires and worker 2 reclaims it.
    with get_sessionmaker()() as db:
        stale = worker.claim(db, "worker-1")
    assert stale is not None
    with get_sessionmaker()() as db:
        assert worker.claim(db, "worker-2") is None  # lease still valid: not double-claimed
        db.execute(update(MediaJob).values(lease_expires_at=func.now() - text("interval '1 second'")))
        db.commit()
    assert worker.process_one("worker-2") == "ready"

    # The stale worker wakes up and tries to finish: nothing changes.
    storage = st.get_storage()
    out = worker.inspect(stale, storage)
    with get_sessionmaker()() as db:
        assert worker.finalize(db, stale, out, storage) == "stale"
        assert worker.retry_later(db, stale, "storage_unavailable") == "stale"
    with get_sessionmaker()() as db:
        assets = db.scalars(select(UploadAsset)).all()
        job = db.scalar(select(MediaJob))
        assert len(assets) == 1 and job.status == "DONE" and job.attempts == 2
        assert db.scalar(select(MediaUpload.asset_id)) == assets[0].id
        assert db.scalar(select(func.count()).select_from(PublishAuditLog)
                         .where(PublishAuditLog.event_type == "media.asset_verified")) == 1
    assert mf.complete(s, cid, up["upload_id"]).json()["asset"]["id"] == str(assets[0].id)  # replay


def test_stale_png_conversion_does_not_promote_an_orphan(world, session_for):
    s = session_for(world.email("bob"), world.password)
    cid, data = _cid(world), fx.png(900, 900)
    up = mf.start(s, cid, size=len(data), content_type="image/png", purpose="FEED_IMAGE").json()
    mf.put(_anon(s), up["put"], data)
    mf.complete(s, cid, up["upload_id"])
    storage = st.get_storage()
    with get_sessionmaker()() as db:
        stale = worker.claim(db, "w1")
    out = worker.inspect(stale, storage)  # w1 converted the PNG, then stalls past its lease
    assert out.derived is not None
    with get_sessionmaker()() as db:
        db.execute(update(MediaJob).values(lease_expires_at=func.now() - text("interval '1 second'")))
        db.commit()
    assert worker.process_one("w2") == "ready"
    with get_sessionmaker()() as db:
        assert worker.finalize(db, stale, out, storage) == "stale"
    assert len(_files("assets")) == 1  # the stale derived JPEG was removed, not left as an orphan


def test_temporary_failures_retry_then_fail_without_calling_media_invalid(world, session_for, monkeypatch):
    s = session_for(world.email("bob"), world.password)
    cid, data = _cid(world), fx.jpeg(1080, 1080)
    up = mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()
    mf.put(_anon(s), up["put"], data)
    mf.complete(s, cid, up["upload_id"])

    def boom(self, key, max_bytes):
        raise st.StorageUnavailable()

    monkeypatch.setattr(st.LocalStorage, "materialize", boom)
    assert worker.process_one("w") == "retry"
    assert mf.status(s, cid, up["upload_id"]).json()["status"] == "RECEIVED"  # still pending, not rejected
    for _ in range(2):
        with get_sessionmaker()() as db:
            db.execute(update(MediaJob).values(run_after=func.now()))
            db.commit()
        worker.process_one("w")
    final = mf.status(s, cid, up["upload_id"]).json()
    assert final["status"] == "FAILED" and final["error"]["code"] == "verification_unavailable"
    with get_sessionmaker()() as db:
        assert db.scalar(select(MediaUpload.quota_released_at)) is not None


def test_quota_is_reserved_atomically_and_released_exactly_once(world, session_for, monkeypatch):
    # T3-14
    data = fx.jpeg(1080, 1080)
    monkeypatch.setattr(get_settings(), "media_client_quota_bytes", 3 * len(data) - 1)
    sessions = [session_for(world.email("bob"), world.password) for _ in range(3)]
    cid = _cid(world)
    barrier, res = threading.Barrier(3), []

    def go(sess):
        barrier.wait()
        res.append(mf.start(sess, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE"))

    th = [threading.Thread(target=go, args=(x,)) for x in sessions]
    [t.start() for t in th]
    [t.join() for t in th]
    codes = sorted(r.status_code for r in res)
    assert codes == [201, 201, 409]
    denied = next(r for r in res if r.status_code == 409).json()["error"]
    assert denied["code"] == "quota_exceeded" and denied["details"]["quota_bytes"] == 3 * len(data) - 1

    ok = [r.json() for r in res if r.status_code == 201]
    s = sessions[0]
    owner = next(x for x in sessions if mf.status(x, cid, ok[0]["upload_id"]).status_code == 200)
    first = owner.client.post(f"/api/clients/{cid}/media/uploads/{ok[0]['upload_id']}/cancel", headers=owner.h())
    with get_sessionmaker()() as db:
        released = db.scalar(select(MediaUpload.quota_released_at).where(MediaUpload.id == ok[0]["upload_id"]))
    again = owner.client.post(f"/api/clients/{cid}/media/uploads/{ok[0]['upload_id']}/cancel", headers=owner.h())
    assert first.json()["status"] == again.json()["status"] == "CANCELLED"
    with get_sessionmaker()() as db:
        assert db.scalar(select(MediaUpload.quota_released_at)
                         .where(MediaUpload.id == ok[0]["upload_id"])) == released  # released once
    assert mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").status_code == 201


def test_open_upload_limit_and_upload_rate_limit(world, session_for, monkeypatch):
    monkeypatch.setattr(get_settings(), "media_max_open_uploads", 2)
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    for _ in range(2):
        assert mf.start(s, cid, size=10, content_type="image/jpeg", purpose="FEED_IMAGE").status_code == 201
    r = mf.start(s, cid, size=10, content_type="image/jpeg", purpose="FEED_IMAGE")
    assert r.status_code == 429 and r.json()["error"]["code"] == "too_many_uploads"


def test_storage_full_keeps_draft_and_upload_retryable(world, session_for, monkeypatch):
    # T3-14 (storage full)
    s = session_for(world.email("bob"), world.password)
    cid, data = _cid(world), fx.jpeg(1080, 1080)
    d = mf.create_draft(s, cid, caption="intact").json()
    up = mf.start(s, cid, size=len(data), content_type="image/jpeg", purpose="FEED_IMAGE").json()

    def full_commit(self, tmp, key):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(st.LocalStorage, "commit_received", full_commit)
    p = mf.put(_anon(s), up["put"], data)
    assert p.status_code == 507 and p.json()["error"]["code"] == "storage_full"
    assert _files("staging") == []  # partial bytes not kept
    monkeypatch.undo()
    assert mf.put(_anon(s), up["put"], data).status_code == 200

    def full_copy(self, src, dst, max_bytes):
        raise st.StorageFull()

    monkeypatch.setattr(st.LocalStorage, "copy_bounded", full_copy)
    c = mf.complete(s, cid, up["upload_id"])
    assert c.status_code == 507 and c.json()["error"]["code"] == "storage_full"
    assert mf.status(s, cid, up["upload_id"]).json()["status"] == "ISSUED"  # can complete again later
    monkeypatch.undo()
    assert mf.complete(s, cid, up["upload_id"]).json()["status"] == "RECEIVED"
    assert s.client.get(f"/api/clients/{cid}/drafts/{d['id']}").json()["caption"] == "intact"


def _orphan(s, cid) -> str:
    return mf.asset_id(s, cid, fx.jpeg(1080, 1080), "image/jpeg")


def test_cleanup_dry_run_changes_nothing_then_apply_purges_orphans(world, session_for):
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    orphan, used = _orphan(s, cid), _orphan(s, cid)
    assert mf.create_draft(s, cid, fmt="FEED_IMAGE", media=[used]).status_code == 201
    stray = _root() / "staging" / cid / ".part-crashed"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_bytes(b"partial")
    import os
    os.utime(stray, (0, 0))
    before = sorted(p.name for p in _files(""))
    storage = st.get_storage()
    with get_sessionmaker()() as db:
        dry = cleanup.run(db, storage, dry_run=True, grace_hours=0)
    assert dry.orphan_assets_purged == [orphan] and dry.stray_deleted == 1
    assert sorted(p.name for p in _files("")) == before  # dry run: nothing deleted
    with get_sessionmaker()() as db:
        assert db.get(UploadAsset, orphan).status == "READY"
        applied = cleanup.run(db, storage, dry_run=False, grace_hours=0)
    assert applied.orphan_assets_purged == [orphan] and not stray.exists()
    with get_sessionmaker()() as db:
        assert db.get(UploadAsset, orphan).status == "PURGED" and db.get(UploadAsset, used).status == "READY"
    assert s.client.get(f"/api/clients/{cid}/assets/{orphan}/preview").status_code == 404
    assert s.client.get(f"/api/clients/{cid}/assets/{used}/preview").status_code == 200
    r = mf.create_draft(s, cid, fmt="FEED_IMAGE", media=[orphan])
    assert r.status_code == 422 and r.json()["error"]["fields"][0]["code"] == "asset_not_ready"


def test_shared_asset_survives_when_one_of_two_posts_is_cancelled(world, session_for):
    # T3-08: two posts reference one asset; one is cancelled (and aged past retention). Cleanup keeps the
    # shared asset and purges only an asset referenced solely by the old cancelled post.
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    shared, only_cancelled = _orphan(s, cid), _orphan(s, cid)
    keep = mf.create_draft(s, cid, fmt="FEED_IMAGE", media=[shared]).json()
    gone = mf.create_draft(s, cid, fmt="CAROUSEL", media=[shared, only_cancelled]).json()
    r = s.client.post(f"/api/clients/{cid}/drafts/{gone['id']}/transitions",
                      json={"action": "cancel", "expected_version": gone["version"]}, headers=s.h())
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED", r.text
    storage = st.get_storage()
    with get_sessionmaker()() as db:
        fresh = cleanup.run(db, storage, dry_run=False, scopes=("cancelled",), grace_hours=0)
    assert fresh.cancelled_assets_purged == []  # cancelled moments ago: still inside retention
    with get_sessionmaker()() as db:
        db.execute(update(ScheduledPost).where(ScheduledPost.id == gone["id"])
                   .values(cancelled_at=func.now() - text("interval '40 days'")))
        db.commit()
        dry = cleanup.run(db, storage, dry_run=True, scopes=("cancelled",), grace_hours=0)
        assert dry.cancelled_assets_purged == [only_cancelled]  # the shared asset is not even a candidate
        applied = cleanup.run(db, storage, dry_run=False, scopes=("cancelled",), grace_hours=0)
    assert applied.cancelled_assets_purged == [only_cancelled]
    with get_sessionmaker()() as db:
        assert db.get(UploadAsset, shared).status == "READY"
        assert db.get(UploadAsset, only_cancelled).status == "PURGED"
    assert s.client.get(f"/api/clients/{cid}/assets/{shared}/preview").status_code == 200
    survivor = s.client.get(f"/api/clients/{cid}/drafts/{keep['id']}").json()
    assert [m["asset_id"] for m in survivor["media"]] == [shared] and survivor["media_check"]["state"] == "complete"


def test_cleanup_waits_for_a_concurrent_attach_and_keeps_the_asset(world, session_for):
    # T3-18: attach holds the client media lock; cleanup blocks on it, then rechecks and keeps the asset.
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    aid = _orphan(s, cid)
    storage = st.get_storage()
    attach_db = get_sessionmaker()()
    lock_client(attach_db, uuid.UUID(cid))  # an in-flight draft save has validated the asset
    result: dict = {}

    def run_cleanup():
        with get_sessionmaker()() as db:
            result["r"] = cleanup.run(db, storage, dry_run=False, scopes=("orphans",), grace_hours=0)

    t = threading.Thread(target=run_cleanup)
    t.start()
    t.join(timeout=1.5)
    assert t.is_alive(), "cleanup must wait for the attach transaction"
    post = ScheduledPost(id=uuid.uuid4(), client_id=uuid.UUID(cid), status="DRAFT", current_revision_no=1)
    attach_db.add(post)
    attach_db.flush()
    rev = PostRevision(client_id=post.client_id, post_id=post.id, revision_no=1, composed_text="race")
    attach_db.add(rev)
    attach_db.flush()
    attach_db.add(PostMediaItem(client_id=post.client_id, revision_id=rev.id, asset_id=uuid.UUID(aid), position=1))
    attach_db.commit()
    attach_db.close()
    t.join(timeout=10)
    assert not t.is_alive()
    assert result["r"].orphan_assets_purged == [] and result["r"].kept_referenced == [aid]
    with get_sessionmaker()() as db:
        assert db.get(UploadAsset, aid).status == "READY"
    assert s.client.get(f"/api/clients/{cid}/assets/{aid}/preview").status_code == 200
