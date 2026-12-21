"""Sign in with Facebook, invites and team management, against the strict Meta stand-in (tests/support/liveflow.py)."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select, text

from flipos_instagram.models import AuthSession, Membership, User
from tests.support import liveflow as lf


@pytest.fixture
def live(monkeypatch):
    v = lf.enable(monkeypatch, publishing=False)
    yield v
    lf.disable()
    assert v.meta.unexpected == []


def _cb(c, live, url, **over):
    q = {"state": parse_qs(urlsplit(url).query)["state"][0], "code": live.meta.code(), **over}
    r = c.get("/api/instagram/callback", params=q, follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]


def _start(c, invite=None):
    r = c.post("/api/auth/facebook/start", json={"invite": invite} if invite else {})
    assert r.status_code == 200, r.text
    return r.json()["authorize_url"]


def _me(c):
    r = c.get("/api/auth/session")
    assert r.status_code == 200, r.text
    return r.json()


def _send(c, path, json=None, method="POST"):
    return c.request(method, path, json=json, headers={"X-CSRF-Token": _me(c)["csrf_token"]})


def _link(c, live):
    r = _send(c, "/api/auth/facebook/link")
    assert r.status_code == 200, r.text
    return _cb(c, live, r.json()["authorize_url"])


def _invite(c, cid, email="dana@example.test", role="editor"):
    r = _send(c, f"/api/clients/{cid}/invites", {"email": email, "role": role})
    assert r.status_code == 201, r.text
    return r.json(), r.json()["url"].split("/invite#")[1]


@pytest.fixture
def sign_in(world, make_client):
    def _go(who):
        c = make_client()
        assert c.post("/api/auth/login", json={"email": world.email(who), "password": world.password}).status_code == 200
        return c
    return _go


@pytest.fixture
def cid(world):
    return str(world.clients["a"].id)


def test_not_offered_without_a_meta_app(make_client):
    c = make_client()
    assert c.get("/api/auth/options").json() == {"facebook": False}
    assert c.post("/api/auth/facebook/start", json={}).status_code == 409


def test_unknown_facebook_account_gets_nothing(world, make_client, live, db):
    c = make_client()
    assert c.get("/api/auth/options").json() == {"facebook": True}
    url = _start(c)
    assert parse_qs(urlsplit(url).query)["scope"] == ["public_profile"]
    assert _cb(c, live, url) == "/login?facebook=no_access"
    assert c.get("/api/auth/session").status_code == 401
    assert db.scalar(select(AuthSession.id)) is None


def test_link_then_sign_in_then_unlink(world, sign_in, make_client, live, db):
    alice = sign_in("alice")
    assert _link(alice, live) == "/settings/team?facebook=linked"
    me = _me(alice)
    assert me["facebook_linked"] and me["facebook_available"] and not me["facebook_only"]
    c = make_client()
    url = _start(c)
    assert _cb(c, live, url) == "/dashboard"
    assert _me(c)["user"]["email"] == world.email("alice")
    assert _cb(c, live, url) == "/login?facebook=expired"                 # the round trip works once
    stored = str([db.execute(text(f"SELECT * FROM {t}")).all() for t in ("users", "auth_sessions", "publish_audit_logs")])
    assert "EAA" not in stored                                            # no Facebook token is kept
    assert _link(sign_in("bob"), live) == "/settings/team?facebook=in_use"   # one Facebook account, one user
    assert _send(alice, "/api/auth/facebook/unlink").json()["facebook_linked"] is False
    c2 = make_client()
    assert _cb(c2, live, _start(c2)) == "/login?facebook=no_access"


def test_round_trip_is_bound_to_browser_session_and_purpose(world, sign_in, make_client, live):
    a, b, forged = make_client(), make_client(), make_client()
    url = _start(a)
    forged.cookies.set("flipos_signin", "e30=.0000")
    assert _cb(b, live, url) == _cb(forged, live, url) == "/login?facebook=expired"
    assert _cb(a, live, url, state="signin." + "x" * 43) == "/login?facebook=expired"
    assert live.meta.count("token") == 0
    assert _cb(b, live, _start(b), error="access_denied") == "/login?facebook=cancelled"
    alice = sign_in("alice")
    url = _send(alice, "/api/auth/facebook/link").json()["authorize_url"]
    _send(alice, "/api/auth/logout")
    alice.post("/api/auth/login", json={"email": world.email("bob"), "password": world.password})
    assert _cb(alice, live, url) == "/settings/team?facebook=expired"     # bob must not get alice's link
    assert not _me(alice)["facebook_linked"]
    assert alice.post("/api/auth/facebook/link").status_code == 403       # no CSRF token
    assert make_client().post("/api/auth/facebook/start", json={},
                              headers={"Origin": "https://evil.test"}).status_code == 403


def test_token_of_another_app_and_inactive_user_are_refused(world, sign_in, make_client, live, db):
    _link(sign_in("alice"), live)
    c = make_client()
    live.meta.app_id = "999999"
    assert _cb(c, live, _start(c)) == "/login?facebook=failed"
    live.meta.app_id = lf.APP_ID
    db.execute(text("UPDATE users SET is_active = false WHERE facebook_user_id IS NOT NULL"))
    db.commit()
    assert _cb(c, live, _start(c)) == "/login?facebook=no_access"


def test_invite_creates_one_member_once(world, sign_in, make_client, live, db, cid):
    alice = sign_in("alice")
    inv, token = _invite(alice, cid)
    assert token not in str(db.execute(text("SELECT * FROM workspace_invites")).all())
    assert alice.get(f"/api/clients/{cid}/invites").json() == [{**inv, "url": None}]
    c = make_client()
    assert c.post("/api/auth/invite", json={"token": token}).json()["role"] == "editor"
    assert _cb(c, live, _start(c, token)) == "/dashboard"
    me = _me(c)
    assert (me["user"]["email"], me["user"]["display_name"]) == ("dana@example.test", "Dana Example")
    assert [(m["client_id"], m["role"]) for m in me["memberships"]] == [(cid, "editor")]
    assert me["facebook_only"] and _send(c, "/api/auth/facebook/unlink").status_code == 409
    assert _send(c, f"/api/clients/{cid}/invites", {"email": "x@example.test", "role": "admin"}).status_code == 403
    assert make_client().post("/api/auth/facebook/start", json={"invite": token}).status_code == 404   # used once
    assert _send(alice, f"/api/clients/{cid}/invites", {"email": "Dana@example.test", "role": "admin"}).status_code == 409


def test_invite_never_opens_an_existing_account(world, sign_in, make_client, live, db, cid):
    carol = world.email("carol")
    _, token = _invite(sign_in("alice"), cid, carol, "viewer")
    c = make_client()
    assert _cb(c, live, _start(c, token)) == "/login?facebook=email_exists"
    assert db.scalar(select(User.facebook_user_id).where(User.email == carol)) is None
    _link(sign_in("carol"), live)                                         # the real owner links, then accepts
    assert _cb(c, live, _start(c, token)) == "/dashboard"
    assert {m["role"] for m in _me(c)["memberships"]} == {"admin", "viewer"}


def test_cancelled_expired_and_foreign_invites(world, sign_in, make_client, live, db, cid):
    alice = sign_in("alice")
    first, token = _invite(alice, cid)
    c = make_client()
    url = _start(c, token)
    assert _send(alice, f"/api/clients/{cid}/invites/{first['id']}", method="DELETE").status_code == 204
    assert _cb(c, live, url) == "/login?facebook=invite_invalid"          # cancelled while at Facebook
    second, token = _invite(alice, cid)
    assert _send(sign_in("carol"), f"/api/clients/{cid}/invites/{second['id']}", method="DELETE").status_code == 404
    db.execute(text("UPDATE workspace_invites SET expires_at = now() - interval '1 second'"))
    db.commit()
    assert c.post("/api/auth/invite", json={"token": token}).status_code == 404
    assert alice.get(f"/api/clients/{cid}/invites").json() == []


def test_removing_a_member_ends_access_but_keeps_one_admin(world, sign_in, db, cid):
    alice, bob = sign_in("alice"), sign_in("bob")
    rows = {m["email"]: m["id"] for m in alice.get(f"/api/clients/{cid}/memberships").json()}
    path, a, b = f"/api/clients/{cid}/memberships/", rows[world.email("alice")], rows[world.email("bob")]
    assert _send(bob, path + a, method="DELETE").status_code == 403
    assert _send(alice, path + b, method="DELETE").status_code == 204
    assert bob.get(f"/api/clients/{cid}/drafts").status_code == 404
    assert db.scalar(select(Membership.id).where(Membership.id == b)) is None
    for m in alice.get(f"/api/clients/{cid}/memberships").json():         # down to the last admin
        if m["id"] != a:
            assert _send(alice, path + m["id"], method="DELETE").status_code == 204
    assert _send(alice, path + a, method="DELETE").status_code == 409
