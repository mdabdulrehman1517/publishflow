"""Prompt 2 acceptance tests: Instagram account connection against the LOCAL simulator.

Real PostgreSQL (isolated flipos_test_* DB), real callback/authorization/storage code, synthetic provider
data only. Case IDs are in each test's first comment.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid

import pytest
from meta_sim.app import LEAKY_FIXTURE_SECRET, sign_event
from sqlalchemy import delete, func, insert, select, text, update

from flipos_instagram.models import (
    ConnectionCredential,
    InstagramConnection,
    Membership,
    OAuthAttempt,
    OAuthSelectionCandidate,
    PostRevision,
    ScheduledPost,
)
from flipos_instagram.providers.base import CandidatePage, ProviderError, RawCandidate
from flipos_instagram.services import connections as svc
from flipos_instagram.services.crypto import new_key_material
from flipos_instagram.settings import get_settings
from tests.support import netguard
from tests.support.simflow import callback, connect, start, status, to_selection
from tests.support.simflow import select as choose


def _live(db, client_id):
    db.expire_all()
    return db.execute(select(InstagramConnection).where(
        InstagramConnection.client_id == client_id, InstagramConnection.environment == "simulated",
        InstagramConnection.status.in_(("ACTIVE", "TEMP_UNAVAILABLE", "NEEDS_REAUTH")))).scalar_one_or_none()


def _count(db, model, **where):
    db.expire_all()
    q = select(func.count()).select_from(model)
    for k, v in where.items():
        q = q.where(getattr(model, k) == v)
    return db.scalar(q)


def _db_dump(db) -> str:
    db.expire_all()
    tables = [r[0] for r in db.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'"))]
    return "\n".join(str(db.execute(text(f"SELECT coalesce(json_agg(t)::text,'') FROM {t} t")).scalar())
                     for t in tables)


# --------------------------------------------------------------------------------------------------
# T2-13 (API half), T2-03: full round trip, page-two selection, reload, client isolation, disconnect
# --------------------------------------------------------------------------------------------------
def test_connect_select_page_two_reload_isolation_disconnect_and_drafts_survive(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a, b = world.clients["a"].id, world.clients["b"].id
    draft = alice.create_draft(a, "caption-only draft from before the connection").json()

    st = to_selection(alice, sim, a)
    sel = st["selection"]
    names = [c["username"] for c in sel["candidates"]]
    # 3 result pages: page 1 = unlinked + events; page 2 = roastery + creator; page 3 = duplicate + incomplete
    assert names == [None, "acme_events_sim", "acme_roastery_sim", "birch_creator_sim"]
    assert sel["skipped_incomplete"] == 1  # incomplete item hidden, duplicate dropped
    unlinked = sel["candidates"][0]
    assert unlinked["eligible"] is False and unlinked["reason"] == "no_linked_instagram" and unlinked["handle"] is None
    assert all(c["handle"] for c in sel["candidates"][1:])
    assert st["state"] == "not_connected" and st["connection"] is None  # nothing stored before the choice

    r = choose(alice, a, st, "acme_roastery_sim")  # explicit choice of the page-two account
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["state"] == "connected" and after["selection"] is None
    c = after["connection"]
    assert c["simulated"] is True and c["username"] == "acme_roastery_sim" and c["account_type"] == "BUSINESS"
    assert c["page_name"] == "Acme Coffee Roastery" and c["token_expiry_known"] is True
    assert set(after["allowed_actions"]) == {"reconnect", "disconnect", "check"}
    assert "token" not in json.dumps(c).replace("token_class", "").replace("token_expires_at", "").replace(
        "token_expiry_known", "")

    # reload: same state from the database
    assert status(alice, a)["connection"]["id"] == c["id"]
    # client isolation: B shows nothing; A's connection is invisible to B's admin
    carol = session_for(world.email("carol"), world.password)
    assert status(carol, b)["state"] == "not_connected"
    assert carol.client.get(f"/api/clients/{a}/instagram").status_code == 404
    # connecting changed neither the actor, the active client nor any role
    sess = alice.client.get("/api/auth/session").json()
    assert sess["active_client_id"] == str(a) and {m["role"] for m in sess["memberships"]} == {"admin"}

    # disconnect (confirmed, generation-checked); the earlier draft still opens, unscheduled
    r = alice.client.post(f"/api/clients/{a}/instagram/disconnect",
                          json={"expected_generation": c["generation"], "confirm": True}, headers=alice.h())
    assert r.status_code == 200 and r.json()["state"] == "not_connected"
    assert _count(db, ConnectionCredential) == 0
    d = alice.client.get(f"/api/clients/{a}/drafts/{draft['id']}").json()
    assert d["caption"] == draft["caption"] and d["status"] == "DRAFT" and d["scheduled_at"] is None
    assert d["target_connection_id"] is None


# --------------------------------------------------------------------------------------------------
# T2-01: wrong session, expired state, replay, changed client, concurrent callbacks
# --------------------------------------------------------------------------------------------------
def test_callback_rejects_wrong_session_expired_replay_and_changed_client(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    cb = sim.consent(start(alice, a)["authorize_url"])

    # another session of the SAME user, and a different user: both refused, attempt untouched
    for other in (session_for(world.email("alice"), world.password), session_for(world.email("bob"), world.password)):
        r = callback(other, cb)
        assert r.status_code == 303 and r.headers["location"] == "/settings/instagram?result=error&reason=session_mismatch"
    # no session at all
    anon = alice.client.__class__(alice.client.app, base_url="http://localhost:3000")
    r = callback(type("S", (), {"client": anon})(), cb)
    assert r.headers["location"].endswith("reason=session_expired")
    assert _count(db, OAuthAttempt, status="PENDING") == 1

    # first real callback works; replaying the same code+state is refused
    assert callback(alice, cb).headers["location"] == "/settings/instagram?result=choose"
    assert callback(alice, cb).headers["location"] == "/settings/instagram?result=error&reason=replayed"

    # expired state
    cb2 = sim.consent(start(alice, a)["authorize_url"])
    db.execute(update(OAuthAttempt).where(OAuthAttempt.status == "PENDING")
               .values(expires_at=func.now() - text("interval '1 second'")))
    db.commit()
    assert callback(alice, cb2).headers["location"].endswith("reason=expired")

    # client switched between start and callback
    cb3 = sim.consent(start(alice, a)["authorize_url"])
    db.add(Membership(user_id=world.users["alice"].id, client_id=world.clients["b"].id, role="admin"))
    db.commit()
    db.execute(text("UPDATE auth_sessions SET active_client_id=:b WHERE user_id=:u"),
               {"b": world.clients["b"].id, "u": world.users["alice"].id})
    db.commit()
    assert callback(alice, cb3).headers["location"].endswith("reason=client_changed")

    assert _live(db, a) is None and _count(db, ConnectionCredential) == 0  # nothing stored by any rejection


def test_only_one_of_two_simultaneous_callbacks_succeeds(world, session_for, sim, db, make_client):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    cb = sim.consent(start(alice, a)["authorize_url"])
    clients = []
    for _ in range(4):
        c = make_client()
        c.cookies.update(alice.client.cookies)
        clients.append(c)
    barrier, results = threading.Barrier(len(clients)), []

    def hit(c):
        barrier.wait()
        results.append(callback(type("S", (), {"client": c})(), cb).headers["location"])

    threads = [threading.Thread(target=hit, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(results).count("/settings/instagram?result=choose") == 1, results
    assert all(r == "/settings/instagram?result=choose" or r.endswith("reason=replayed") for r in results), results
    assert _count(db, OAuthSelectionCandidate) == 4  # exactly one set of candidates
    assert sim.state.counters["codes_redeemed"] == 1


# --------------------------------------------------------------------------------------------------
# T2-02: cancel or partial scopes -> missing step shown, no ready-to-publish state
# --------------------------------------------------------------------------------------------------
def test_cancel_and_partial_permissions_store_nothing(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id

    r = callback(alice, sim.consent(start(alice, a)["authorize_url"], decision="cancel"))
    assert r.headers["location"] == "/settings/instagram?result=cancelled&reason=cancelled"
    st = status(alice, a)
    assert st["state"] == "not_connected" and st["last_attempt"]["status"] == "CANCELLED"

    url = start(alice, a)["authorize_url"]
    r = callback(alice, sim.consent(url, scopes=["sim_pages_show_list", "sim_instagram_basic"]))
    assert r.headers["location"].endswith("result=error&reason=missing_permissions")
    st = status(alice, a)
    assert st["state"] == "not_connected" and st["connection"] is None and st["selection"] is None
    assert st["last_attempt"]["missing_scopes"] == ["sim_instagram_content_publish"]
    assert "permission" in st["last_attempt"]["message"]
    assert _count(db, InstagramConnection, environment="simulated") == 0
    assert db.scalar(select(func.count()).select_from(OAuthAttempt).where(
        OAuthAttempt.candidate_token_ct.is_not(None) | OAuthAttempt.pkce_verifier_ct.is_not(None))) == 0


# --------------------------------------------------------------------------------------------------
# T2-03: forged / foreign selection handles
# --------------------------------------------------------------------------------------------------
def test_forged_or_foreign_selection_handle_is_rejected(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    carol = session_for(world.email("carol"), world.password)
    a, b = world.clients["a"].id, world.clients["b"].id
    st = to_selection(alice, sim, a)
    aid = st["selection"]["attempt_id"]
    url = f"/api/clients/{a}/instagram/attempts/{aid}/select"
    for forged in ("0" * 64, uuid.uuid4().hex * 2):
        r = alice.client.post(url, json={"handle": forged}, headers=alice.h())
        assert r.status_code == 404
    # the real handle replayed from another session of the same user: attempt is not theirs
    alice2 = session_for(world.email("alice"), world.password)
    good = st["selection"]["candidates"][2]["handle"]
    assert alice2.client.post(url, json={"handle": good}, headers=alice2.h()).status_code == 404
    # carol's own attempt + handle for client B cannot be used inside client A, and vice versa
    st_b = to_selection(carol, sim, b)
    hb = st_b["selection"]["candidates"][1]["handle"]
    r = alice.client.post(f"/api/clients/{a}/instagram/attempts/{st_b['selection']['attempt_id']}/select",
                          json={"handle": hb}, headers=alice.h())
    assert r.status_code == 404
    r = carol.client.post(f"/api/clients/{b}/instagram/attempts/{aid}/select", json={"handle": good},
                          headers=carol.h())
    assert r.status_code == 404
    assert _count(db, InstagramConnection, environment="simulated") == 0


# --------------------------------------------------------------------------------------------------
# T2-04: personal account, unlinked Page, Creator asking for Stories
# --------------------------------------------------------------------------------------------------
def test_ineligible_accounts_get_specific_messages_and_are_blocked(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    st = to_selection(alice, sim, a, person="pat")
    by = {c["page_name"]: c for c in st["selection"]["candidates"]}
    assert by["Pat's Bakery"]["reason"] == "personal_account" and "professional" in by["Pat's Bakery"]["reason_message"]
    assert by["Pat Unlinked Page"]["reason"] == "no_linked_instagram"
    assert all(c["handle"] is None for c in by.values())
    # even with a correctly derived handle (UI bypassed), the server refuses an ineligible account
    cand = db.scalar(select(OAuthSelectionCandidate).where(OAuthSelectionCandidate.ineligible_reason == "personal_account"))
    sess_id = db.scalar(select(OAuthAttempt.session_id).where(OAuthAttempt.id == cand.attempt_id))
    r = alice.client.post(f"/api/clients/{a}/instagram/attempts/{cand.attempt_id}/select",
                          json={"handle": svc._selection_handle(sess_id, cand.id)}, headers=alice.h())
    assert r.status_code == 422 and r.json()["error"]["code"] == "account_ineligible"
    assert "personal Instagram account" in r.json()["error"]["message"]

    # Creator: connectable for feed, but Stories are recorded as unsupported and blocked server-side
    out = connect(alice, sim, a, username="birch_creator_sim")
    caps = out["connection"]["capabilities"]
    assert caps["feed_image"]["allowed"] is True
    assert caps["story"] == {"allowed": False, "reason": svc.CAPABILITY_REASONS["story"]}
    with pytest.raises(svc.AppError) as ei:
        svc.require_capability(_live(db, a), "story")
    assert ei.value.status_code == 422 and ei.value.code == "capability_unsupported"
    svc.require_capability(_live(db, a), "feed_image")  # allowed: no error
    # the DB itself refuses to store a PERSONAL connection
    with pytest.raises(Exception, match="account_type_valid"):
        db.execute(update(InstagramConnection).where(InstagramConnection.client_id == a,
                                                     InstagramConnection.environment == "simulated")
                   .values(account_type="PERSONAL"))
    db.rollback()


# --------------------------------------------------------------------------------------------------
# T2-05: temporary outage vs confirmed revocation
# --------------------------------------------------------------------------------------------------
def test_health_check_retries_outage_and_blocks_only_on_confirmed_revocation(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    bob = session_for(world.email("bob"), world.password)  # editor: may check, may not manage
    a = world.clients["a"].id
    connect(alice, sim, a)
    check = f"/api/clients/{a}/instagram/check"

    sim.state.outage = True
    r = bob.client.post(check, headers=bob.h())
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "temporarily_unavailable" and r.json()["attempts"] == 3
    st = status(alice, a)
    assert st["state"] == "temporarily_unavailable" and st["connection"]["status"] == "TEMP_UNAVAILABLE"
    assert _count(db, ConnectionCredential) == 1  # nothing blocked or deleted on an outage
    assert "check" in st["allowed_actions"]

    sim.state.outage = False
    r = bob.client.post(check, headers=bob.h())
    assert r.json()["status"] == "ok" and status(alice, a)["state"] == "connected"

    sim.http.post("/sim/admin/revoke-person", params={"person": "avery"})
    r = bob.client.post(check, headers=bob.h())
    assert r.json()["status"] == "reconnect_required" and r.json()["attempts"] == 1  # confirmed: no retries
    st = status(alice, a)
    assert st["state"] == "reconnect_required" and "check" not in st["allowed_actions"]
    assert "reconnect" in st["allowed_actions"]
    assert _count(db, ConnectionCredential) == 0  # obsolete credential removed
    assert bob.client.post(f"/api/clients/{a}/instagram/connect", json={}, headers=bob.h()).status_code == 403


# --------------------------------------------------------------------------------------------------
# T2-06: disconnect races renewal; reconnect changes the account; posts never move
# --------------------------------------------------------------------------------------------------
def test_disconnect_racing_renewal_cannot_restore_credentials(world, session_for, sim, db):
    from flipos_instagram.db import get_sessionmaker

    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    gen = connect(alice, sim, a)["connection"]["generation"]

    def disconnect_now():  # runs while the renewal holds a fresh token but has not written it
        r = alice.client.post(f"/api/clients/{a}/instagram/disconnect",
                              json={"expected_generation": gen, "confirm": True}, headers=alice.h())
        assert r.status_code == 200, r.text

    with get_sessionmaker()() as s:
        assert svc.renew(s, a, before_write=disconnect_now) is False
    conn = db.scalar(select(InstagramConnection).where(InstagramConnection.client_id == a,
                                                       InstagramConnection.environment == "simulated"))
    db.refresh(conn)
    assert conn.status == "DISCONNECTED" and conn.generation == gen + 1
    assert _count(db, ConnectionCredential) == 0
    # and a normal renewal on a live connection works and bumps the generation
    gen2 = connect(alice, sim, a)["connection"]["generation"]
    with get_sessionmaker()() as s:
        assert svc.renew(s, a) is True
    assert _live(db, a).generation == gen2 + 1 and _count(db, ConnectionCredential) == 1


def test_reconnect_with_a_different_account_requires_confirmation_and_never_moves_posts(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    old = connect(alice, sim, a)["connection"]
    # a post already written for the old account (inserted directly: drafts cannot target yet)
    post = ScheduledPost(client_id=a, status="DRAFT", target_connection_id=old["id"])
    db.add(post)
    db.flush()
    db.add(PostRevision(client_id=a, post_id=post.id, revision_no=1, composed_text="for the old handle",
                        target_connection_id=old["id"]))
    db.commit()

    st = to_selection(alice, sim, a, person="morgan")
    assert st["selection"]["replaces_username"] == "acme_roastery_sim"
    r = choose(alice, a, st, "acme_newhandle_sim")
    assert r.status_code == 409 and r.json()["error"]["code"] == "replacement_requires_confirmation"
    assert _live(db, a).display_username == "acme_roastery_sim"  # unchanged until confirmed
    r = choose(alice, a, st, "acme_newhandle_sim", confirm_replace=True)
    assert r.status_code == 200, r.text
    new = r.json()["connection"]
    assert new["id"] != old["id"] and new["username"] == "acme_newhandle_sim"
    # T2-08: Morgan's provider did not state an expiry -> stored and shown as unknown
    assert new["token_expires_at"] is None and new["token_expiry_known"] is False
    assert new["data_access_expires_at"] is None
    db.expire_all()
    old_row = db.get(InstagramConnection, uuid.UUID(old["id"]))
    assert old_row.status == "DISCONNECTED" and old_row.disconnect_reason == "replaced"
    assert _count(db, ConnectionCredential, connection_id=old_row.id) == 0
    p = db.get(ScheduledPost, post.id)
    assert str(p.target_connection_id) == old["id"]
    assert str(db.scalar(select(PostRevision.target_connection_id).where(PostRevision.post_id == post.id))) == old["id"]


# --------------------------------------------------------------------------------------------------
# T2-07: a fixture secret inside a provider exception never persists or reaches a client
# --------------------------------------------------------------------------------------------------
def test_provider_secrets_never_reach_logs_db_responses_or_redirects(world, session_for, sim, db, caplog):
    caplog.set_level(logging.DEBUG)
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    seen: list[str] = []

    r = callback(alice, sim.consent(start(alice, a)["authorize_url"], person="broken"))
    seen += [r.headers["location"], r.text, json.dumps(dict(r.headers))]
    assert r.headers["location"].endswith("result=error&reason=upstream_unavailable")
    st = alice.client.get(f"/api/clients/{a}/instagram")
    seen.append(st.text)
    assert "temporarily unavailable" in st.json()["last_attempt"]["message"]

    # a successful connection: the real access/page tokens exist only as ciphertext
    out = connect(alice, sim, a)
    seen.append(json.dumps(out))
    raw_tokens = list(sim.state.tokens) + list(sim.state.page_tokens)
    assert raw_tokens
    dump = _db_dump(db)
    logs = caplog.text + "\n".join(str(rec.args) for rec in caplog.records)
    for secret in [LEAKY_FIXTURE_SECRET, *raw_tokens]:
        assert secret not in dump, "secret persisted in the database"
        assert secret not in logs, "secret in logs"
        assert all(secret not in s for s in seen), "secret in an API response or redirect"
    cred = db.scalar(select(ConnectionCredential))
    assert cred.ciphertext.startswith("v1.t1.")


def test_access_log_lines_are_redacted():
    from flipos_instagram import logredact

    logredact.install()
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("127.0.0.1:5", "GET", "/api/instagram/callback?code=abc123&state=xyz789", "1.1", 303),
                            None)
    for f in logging.getLogger("uvicorn.access").filters:
        f.filter(rec)
    msg = rec.getMessage()
    assert "abc123" not in msg and "xyz789" not in msg and "code=[redacted]&state=[redacted]" in msg
    assert logredact.redact("Authorization: Bearer simtok_SECRET") == "Authorization: Bearer [redacted]"
    assert logredact.redact('{"access_token": "EAAG123"}') == '{"access_token": "[redacted]"}'


# --------------------------------------------------------------------------------------------------
# T2-08: key rotation and unknown expiry (unknown expiry also asserted in the reconnect test)
# --------------------------------------------------------------------------------------------------
def test_key_rotation_keeps_old_records_readable_and_missing_key_fails_closed(world, session_for, sim, db, monkeypatch):
    from pydantic import SecretStr

    from flipos_instagram.db import get_sessionmaker

    s = get_settings()
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    connect(alice, sim, a)
    old_keys = s.token_encryption_keys.get_secret_value()
    before = db.scalar(select(ConnectionCredential.ciphertext))
    assert before.startswith("v1.t1.")

    # 1. new active key, old key still listed: old record readable (health check decrypts it)
    monkeypatch.setattr(s, "token_encryption_keys", SecretStr(f"t2:{new_key_material()},{old_keys}"))
    monkeypatch.setattr(s, "token_encryption_active_key", "t2")
    assert alice.client.post(f"/api/clients/{a}/instagram/check", headers=alice.h()).json()["status"] == "ok"
    # 2. rotate: everything re-encrypted under t2
    with get_sessionmaker()() as sess:
        assert svc.rotate_token_keys(sess)["credentials"] == 1
    db.expire_all()
    assert db.scalar(select(ConnectionCredential.key_id)) == "t2"
    # 3. drop the old key: still readable
    t2_only = s.token_encryption_keys.get_secret_value().split(",")[0]
    monkeypatch.setattr(s, "token_encryption_keys", SecretStr(t2_only))
    assert alice.client.post(f"/api/clients/{a}/instagram/check", headers=alice.h()).json()["status"] == "ok"

    # 4. missing key: connection operations fail closed, stored ciphertext untouched, drafts still work
    snapshot = db.scalar(select(ConnectionCredential.ciphertext))
    monkeypatch.setattr(s, "token_encryption_keys", None)
    for path in ("/connect", "/check"):
        r = alice.client.post(f"/api/clients/{a}/instagram{path}", json={}, headers=alice.h())
        assert r.status_code == 503 and r.json()["error"]["code"] == "token_key_unavailable", r.text
    assert alice.client.get(f"/api/clients/{a}/instagram").status_code == 200
    assert alice.create_draft(a, "still works").status_code == 201
    # a key ring that no longer has the record's key: also fails closed, no rewrite
    monkeypatch.setattr(s, "token_encryption_keys", SecretStr(f"t9:{new_key_material()}"))
    monkeypatch.setattr(s, "token_encryption_active_key", "t9")
    r = alice.client.post(f"/api/clients/{a}/instagram/check", headers=alice.h())
    assert r.status_code == 503 and r.json()["error"]["code"] == "token_key_unavailable"
    with get_sessionmaker()() as sess, pytest.raises(Exception, match="not configured"):
        svc.rotate_token_keys(sess)
    db.expire_all()
    assert db.scalar(select(ConnectionCredential.ciphertext)) == snapshot
    # session secret is never accepted as a token key
    monkeypatch.setattr(s, "token_encryption_keys", SecretStr(f"t9:{s.session_secret.get_secret_value()}"))
    assert alice.client.post(f"/api/clients/{a}/instagram/connect", json={}, headers=alice.h()).status_code == 503


# --------------------------------------------------------------------------------------------------
# T2-10: disabled mode, no real provider traffic, production refuses simulation, live publishing
# --------------------------------------------------------------------------------------------------
def test_disabled_mode_keeps_sign_in_and_drafts_working_and_blocks_connection(world, session_for, db):
    assert get_settings().instagram_provider_mode == "disabled"
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    assert alice.client.get("/api/auth/session").json()["instagram_provider_mode"] == "disabled"
    st = status(alice, a)
    assert st["state"] == "disabled" and st["allowed_actions"] == [] and st["provider_mode"] == "disabled"
    r = alice.client.post(f"/api/clients/{a}/instagram/connect", json={}, headers=alice.h())
    assert r.status_code == 409 and r.json()["error"]["code"] == "provider_disabled"
    r = alice.client.get("/api/instagram/callback", params={"state": "x" * 40, "code": "y"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("reason=invalid_state")
    r = alice.client.post("/api/provider-events/simulated", content=b"{}")
    assert r.status_code == 404
    d = alice.create_draft(a, "disabled mode draft")
    assert d.status_code == 201
    assert alice.client.get(f"/api/clients/{a}/drafts/{d.json()['id']}").json()["caption"] == "disabled mode draft"
    assert alice.client.get("/health/ready").status_code == 200


@pytest.mark.parametrize(("env", "match"), [
    ({"APP_ENV": "production", "COOKIE_SECURE": "true", "INSTAGRAM_PROVIDER_MODE": "simulated"}, "not allowed"),
    ({"INSTAGRAM_PROVIDER_MODE": "simulated", "META_APP_SECRET": "x" * 32}, "must not be combined"),
    ({"INSTAGRAM_PROVIDER_MODE": "simulated", "META_APP_ID": "123"}, "must not be combined"),
    ({"INSTAGRAM_PROVIDER_MODE": "live"}, "META_APP_ID is not set"),
    ({"LIVE_PUBLISHING_ENABLED": "true"}, "LIVE_PUBLISHING_ENABLED=true is refused"),
    ({"PUBLIC_WEB_ORIGIN": "http://web:3000"}, "PUBLIC_WEB_ORIGIN"),
])
def test_unsafe_provider_configurations_refuse_to_start(monkeypatch, env, match):
    from flipos_instagram.settings import Settings

    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValueError, match=match):
        Settings()


def test_no_real_provider_traffic_happened_and_the_guard_works(world, session_for, sim):
    alice = session_for(world.email("alice"), world.password)
    connect(alice, sim, world.clients["a"].id)
    assert netguard.blocked == [], f"unexpected outbound lookups: {netguard.blocked}"
    import httpx

    with pytest.raises((OSError, httpx.ConnectError), match="blocked DNS lookup"):
        httpx.get("https://graph.facebook.com/", timeout=1)
    assert netguard.blocked[-1] == "graph.facebook.com"
    netguard.blocked.clear()


def test_simulator_refuses_production():
    import importlib
    import os

    import meta_sim.app as sim_mod

    os.environ["APP_ENV"] = "production"
    try:
        with pytest.raises(RuntimeError, match="refuses"):
            importlib.reload(sim_mod)
    finally:
        os.environ["APP_ENV"] = "test"
        importlib.reload(sim_mod)


# --------------------------------------------------------------------------------------------------
# T2-11: membership lost, logout, client change, foreign handle (foreign handle: see T2-03 test)
# --------------------------------------------------------------------------------------------------
def test_lost_membership_logout_or_client_switch_never_creates_or_discloses_a_connection(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id

    # (a) membership removed between consent and selection
    st = to_selection(alice, sim, a)
    db.execute(delete(Membership).where(Membership.user_id == world.users["alice"].id, Membership.client_id == a))
    db.commit()
    r = choose(alice, a, st, "acme_roastery_sim")
    assert r.status_code == 404 and "acme" not in r.text
    assert alice.client.get(f"/api/clients/{a}/instagram").status_code == 404
    assert _live(db, a) is None
    db.add(Membership(user_id=world.users["alice"].id, client_id=a, role="admin"))
    db.commit()

    # (b) role downgraded between consent and callback
    cb = sim.consent(start(alice, a)["authorize_url"])
    db.execute(update(Membership).where(Membership.user_id == world.users["alice"].id, Membership.client_id == a)
               .values(role="editor"))
    db.commit()
    assert callback(alice, cb).headers["location"].endswith("reason=not_authorized")
    db.execute(update(Membership).where(Membership.user_id == world.users["alice"].id, Membership.client_id == a)
               .values(role="admin"))
    db.commit()

    # (c) client switch drops the pending choice of the previous client
    st = to_selection(alice, sim, a)
    db.add(Membership(user_id=world.users["alice"].id, client_id=world.clients["b"].id, role="admin"))
    db.commit()
    r = alice.client.post("/api/auth/select-client", json={"client_id": str(world.clients["b"].id)}, headers=alice.h())
    assert r.status_code == 200
    assert choose(alice, a, st, "acme_roastery_sim").status_code == 409  # attempt invalidated
    assert status(alice, world.clients["b"].id)["selection"] is None  # nothing leaks into B

    # (d) logout: a late callback and a late confirmation both fail
    alice.client.post("/api/auth/select-client", json={"client_id": str(a)}, headers=alice.h())
    cb = sim.consent(start(alice, a)["authorize_url"])
    assert alice.client.post("/api/auth/logout", headers=alice.h()).status_code == 204
    assert callback(alice, cb).headers["location"].endswith("reason=session_expired")
    assert _live(db, a) is None and _count(db, ConnectionCredential) == 0
    assert db.scalar(select(func.count()).select_from(OAuthAttempt).where(OAuthAttempt.status.in_(
        ("PENDING", "EXCHANGING", "AWAITING_SELECTION")))) == 0


# --------------------------------------------------------------------------------------------------
# T2-12: disconnect while an earlier flow is paused right before its DB write
# --------------------------------------------------------------------------------------------------
class _Pausing:
    """Wraps the simulator adapter and blocks one method until released."""

    def __init__(self, inner, method: str):
        self._inner, self._method = inner, method
        self.reached, self.release = threading.Event(), threading.Event()

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if name != self._method:
            return attr

        def paused(*a, **kw):
            result = attr(*a, **kw)
            self.reached.set()
            assert self.release.wait(30)
            return result
        return paused


def test_disconnect_during_paused_confirmation_wins_and_prior_generation_cannot_restore(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    original = connect(alice, sim, a)["connection"]
    st = to_selection(alice, sim, a)  # reconnect attempt, now at the choice step

    pausing = _Pausing(sim.adapter, "get_account")  # revalidation = last step before the write
    sim.use(pausing)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", choose(alice, a, st, "acme_events_sim", True)))
    t.start()
    assert pausing.reached.wait(30)
    sim.use(sim.adapter)
    r = alice.client.post(f"/api/clients/{a}/instagram/disconnect",
                          json={"expected_generation": original["generation"], "confirm": True}, headers=alice.h())
    assert r.status_code == 200, r.text
    pausing.release.set()
    t.join(30)
    assert out["r"].status_code == 409 and out["r"].json()["error"]["code"] == "attempt_not_open"
    assert _live(db, a) is None and _count(db, ConnectionCredential) == 0


def test_disconnect_during_paused_callback_discards_its_candidates(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    original = connect(alice, sim, a)["connection"]
    cb = sim.consent(start(alice, a)["authorize_url"])
    pausing = _Pausing(sim.adapter, "list_candidates")
    sim.use(pausing)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", callback(alice, cb)))
    t.start()
    assert pausing.reached.wait(30)
    sim.use(sim.adapter)
    r = alice.client.post(f"/api/clients/{a}/instagram/disconnect",
                          json={"expected_generation": original["generation"], "confirm": True}, headers=alice.h())
    assert r.status_code == 200
    pausing.release.set()
    t.join(30)
    assert out["r"].headers["location"].endswith("reason=attempt_invalidated")
    assert _count(db, OAuthSelectionCandidate) == 0 and _live(db, a) is None


def test_failed_replacement_keeps_the_original_valid_connection(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    original = connect(alice, sim, a)["connection"]
    for person in ("broken", "malformed", "loop", "empty"):
        r = callback(alice, sim.consent(start(alice, a)["authorize_url"], person=person))
        assert "result=error" in r.headers["location"], (person, r.headers["location"])
    r = callback(alice, sim.consent(start(alice, a)["authorize_url"], decision="cancel"))
    assert "result=cancelled" in r.headers["location"]
    st = status(alice, a)
    assert st["state"] == "connected" and st["connection"]["id"] == original["id"]
    assert st["connection"]["generation"] == original["generation"]
    assert alice.client.post(f"/api/clients/{a}/instagram/check", headers=alice.h()).json()["status"] == "ok"


# --------------------------------------------------------------------------------------------------
# T2-14: looping cursor, malformed response, timeout -> bounded, recoverable
# --------------------------------------------------------------------------------------------------
def test_loop_malformed_and_timeout_end_quickly_and_a_fresh_attempt_works(world, session_for, sim, db, monkeypatch):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    for person, reason in (("loop", "pagination_loop"), ("malformed", "malformed"), ("empty", "no_pages")):
        t0 = time.monotonic()
        r = callback(alice, sim.consent(start(alice, a)["authorize_url"], person=person))
        assert r.headers["location"].endswith(f"reason={reason}"), r.headers["location"]
        assert time.monotonic() - t0 < 5
        assert status(alice, a)["last_attempt"]["failure_code"] == reason

    # never-ending distinct cursors with a slow provider: the overall deadline ends discovery
    s = get_settings()
    monkeypatch.setattr(s, "discovery_deadline_seconds", 0.6)
    monkeypatch.setattr(s, "discovery_max_pages", 100)

    class Slow:
        n = 0

        def list_candidates(self, *, user_token, cursor):
            Slow.n += 1
            time.sleep(0.2)
            return CandidatePage(items=[RawCandidate("p", "P", None, None, None, {})], next_cursor=f"c{Slow.n}")

    t0 = time.monotonic()
    with pytest.raises(ProviderError) as ei:
        svc.discover(Slow(), "tok")
    assert ei.value.category == "timeout" and time.monotonic() - t0 < 1.5
    monkeypatch.setattr(s, "discovery_max_pages", 3)
    monkeypatch.setattr(s, "discovery_deadline_seconds", 30)
    with pytest.raises(ProviderError) as ei:
        svc.discover(Slow(), "tok")
    assert ei.value.category == "too_many_pages"

    # recoverable: a fresh attempt completes
    monkeypatch.setattr(s, "discovery_max_pages", 10)
    assert connect(alice, sim, a)["state"] == "connected"


# --------------------------------------------------------------------------------------------------
# Roles, cross-client endpoints (T1-05 for connection routes), signed deauthorize / data deletion
# --------------------------------------------------------------------------------------------------
def test_connection_endpoints_respect_roles_and_other_clients_get_404(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    connect(alice, sim, a)
    carol = session_for(world.email("carol"), world.password)
    attempt = uuid.uuid4()
    for method, path, body in [
        ("get", "", None), ("post", "/connect", {}), ("post", "/check", None),
        ("post", "/disconnect", {"expected_generation": 1, "confirm": True}),
        ("post", f"/attempts/{attempt}/select", {"handle": "x" * 64}), ("post", f"/attempts/{attempt}/cancel", None),
    ]:
        r = getattr(carol.client, method)(f"/api/clients/{a}/instagram{path}", headers=carol.h(),
                                          **({"json": body} if body is not None else {}))
        assert r.status_code == 404, (path, r.status_code)
        assert "acme_roastery_sim" not in r.text
    dave = session_for(world.email("dave"), world.password)  # viewer
    assert status(dave, a)["allowed_actions"] == []
    assert status(dave, a)["connection"]["username"] == "acme_roastery_sim"
    for path in ("/connect", "/check"):
        assert dave.client.post(f"/api/clients/{a}/instagram{path}", json={}, headers=dave.h()).status_code == 403
    # CSRF and Origin still apply to every connection mutation
    assert alice.client.post(f"/api/clients/{a}/instagram/connect", json={}).status_code == 403
    r = alice.client.post(f"/api/clients/{a}/instagram/connect", json={},
                          headers={**alice.h(), "Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "origin_not_allowed"
    # an arbitrary return path is not accepted
    r = alice.client.post(f"/api/clients/{a}/instagram/connect", json={"return_path": "https://evil.example/"},
                          headers=alice.h())
    assert r.status_code == 422


def test_signed_deauthorize_and_data_deletion_events(world, session_for, sim, db):
    alice = session_for(world.email("alice"), world.password)
    a = world.clients["a"].id
    secret = get_settings().sim_client_secret.get_secret_value()
    connect(alice, sim, a)

    def send(body: dict, sig: str | None = None):
        raw = json.dumps(body).encode()
        return alice.client.post("/api/provider-events/simulated", content=raw,
                                 headers={"X-Sim-Signature": sig or sign_event(secret, raw)})

    ev = {"event_id": "e1", "type": "deauthorize", "user_id": "fbu-avery"}
    assert send(ev, sig="t=1,v1=00").status_code == 401
    assert send(ev, sig=sign_event("wrong-secret", json.dumps(ev).encode())).status_code == 401
    old = sign_event(secret, json.dumps(ev).encode(), ts=int(time.time()) - 3600)
    assert send(ev, sig=old).status_code == 401
    assert _live(db, a) is not None
    r = send(ev)
    assert r.status_code == 200 and r.json()["connections_affected"] == 1
    row = db.scalar(select(InstagramConnection).where(InstagramConnection.environment == "simulated"))
    db.refresh(row)
    assert row.status == "DISCONNECTED" and row.disconnect_reason == "provider_deauthorized"
    assert _count(db, ConnectionCredential) == 0
    r = send({"event_id": "e2", "type": "data_deletion", "user_id": "fbu-avery"})
    assert r.status_code == 200
    db.refresh(row)
    assert row.display_username is None and row.page_name is None and row.provider_user_id is None
    assert row.provider_account_id.startswith("sim:")  # opaque ID kept so old posts still resolve


def test_identity_columns_are_immutable_and_namespaces_are_enforced(world, db):
    conn = world.conns["a"]
    with pytest.raises(Exception, match="immutable"):
        db.execute(update(InstagramConnection).where(InstagramConnection.id == conn.id).values(environment="live"))
    db.rollback()
    with pytest.raises(Exception, match="identity_namespace"):
        db.execute(insert(InstagramConnection).values(client_id=world.clients["a"].id, provider_account_id="sim:1",
                                                      status="ACTIVE", environment="live"))
    db.rollback()
    with pytest.raises(Exception, match="identity_namespace"):
        db.execute(insert(InstagramConnection).values(client_id=world.clients["a"].id, provider_account_id="17841",
                                                      status="ACTIVE", environment="simulated"))
    db.rollback()
