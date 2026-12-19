import uuid

from sqlalchemy import insert, select, update

from flipos_instagram.models import Membership, PostRevision, PublishAuditLog, ScheduledPost
from tests.support import factories


def _post_in(db, client, status="DRAFT", **extra):
    p = ScheduledPost(client_id=client.id, status=status, **extra)
    db.add(p)
    db.flush()
    db.add(PostRevision(client_id=client.id, post_id=p.id, revision_no=1, composed_text="secret of " + client.slug))
    db.commit()
    return p


def test_cannot_touch_another_clients_post_media_audit_or_import_ids(world, session_for, db):
    # T1-05
    foreign_post = _post_in(db, world.clients["b"])
    asset = factories.add_asset(db, world.clients["b"])
    db.execute(insert(PublishAuditLog).values(client_id=world.clients["b"].id, post_id=foreign_post.id,
                                              actor_type="SYSTEM", event_type="x"))
    db.commit()
    alice = session_for(world.email("alice"), world.password)  # admin of A only
    a, b = str(world.clients["a"].id), str(world.clients["b"].id)

    # 1. substituting the foreign client id in the path
    for method, url, body in [
        ("get", f"/api/clients/{b}/drafts", None),
        ("get", f"/api/clients/{b}/drafts/{foreign_post.id}", None),
        ("get", f"/api/clients/{b}/audit-events", None),
        ("get", f"/api/clients/{b}/assets/{asset.id}", None),
        ("get", f"/api/clients/{b}/memberships", None),
        ("post", f"/api/clients/{b}/drafts", {"caption": "x"}),
        ("patch", f"/api/clients/{b}/drafts/{foreign_post.id}", {"caption": "x", "expected_revision": 1}),
        ("post", f"/api/clients/{b}/drafts/{foreign_post.id}/transitions", {"action": "cancel", "expected_version": 1}),
    ]:
        r = getattr(alice.client, method)(url, headers=alice.h("k-" + uuid.uuid4().hex), **({"json": body} if body else {}))
        assert r.status_code == 404, (method, url, r.status_code, r.text)
        assert "secret of" not in r.text

    # 2. own client path but foreign object id
    for url in (f"/api/clients/{a}/drafts/{foreign_post.id}", f"/api/clients/{a}/assets/{asset.id}"):
        assert alice.client.get(url).status_code == 404
    r = alice.client.patch(f"/api/clients/{a}/drafts/{foreign_post.id}",
                           json={"caption": "hijack", "expected_revision": 1}, headers=alice.h())
    assert r.status_code == 404
    r = alice.client.post(f"/api/clients/{a}/drafts/{foreign_post.id}/transitions",
                          json={"action": "cancel", "expected_version": 1}, headers=alice.h())
    assert r.status_code == 404
    events = alice.client.get(f"/api/clients/{a}/audit-events", params={"post_id": str(foreign_post.id)}).json()
    assert events == []

    # 3. nothing changed
    db.expire_all()
    p = db.get(ScheduledPost, foreign_post.id)
    assert p.status == "DRAFT" and p.current_revision_no == 1 and p.version == 1
    # 4. lists never mix tenants
    _post_in(db, world.clients["a"])
    items = alice.client.get(f"/api/clients/{a}/drafts").json()["items"]
    assert len(items) == 1 and items[0]["client_id"] == a


def test_unauthenticated_requests_are_rejected_everywhere(world, make_client, db):
    p = _post_in(db, world.clients["a"])
    c = make_client()
    a = str(world.clients["a"].id)
    for url in (f"/api/clients/{a}/drafts", f"/api/clients/{a}/drafts/{p.id}", f"/api/clients/{a}/audit-events",
                f"/api/clients/{a}/memberships", f"/api/clients/{a}/assets/{uuid.uuid4()}"):
        assert c.get(url).status_code == 401, url


def test_editor_cannot_grant_themselves_admin(world, session_for, db):
    # T1-06
    bob = session_for(world.email("bob"), world.password)  # editor in A
    a = str(world.clients["a"].id)
    bob_membership = db.scalar(select(Membership).where(Membership.user_id == world.users["bob"].id))
    r = bob.client.patch(f"/api/clients/{a}/memberships/{bob_membership.id}", json={"role": "admin"}, headers=bob.h())
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    # smuggling a role through other bodies is rejected, not ignored
    r = bob.client.post("/api/auth/select-client", json={"client_id": a, "role": "admin"}, headers=bob.h())
    assert r.status_code == 422
    # listing members is admin-only too
    assert bob.client.get(f"/api/clients/{a}/memberships").status_code == 403
    db.expire_all()
    assert db.get(Membership, bob_membership.id).role == "editor"


def test_admin_can_change_roles_but_not_remove_last_admin(world, session_for, db):
    alice = session_for(world.email("alice"), world.password)
    a = str(world.clients["a"].id)
    members = alice.client.get(f"/api/clients/{a}/memberships").json()
    bob_m = next(m for m in members if m["email"] == world.email("bob"))
    alice_m = next(m for m in members if m["email"] == world.email("alice"))
    assert alice.client.patch(f"/api/clients/{a}/memberships/{bob_m['id']}", json={"role": "approver"},
                              headers=alice.h()).json()["role"] == "approver"
    r = alice.client.patch(f"/api/clients/{a}/memberships/{alice_m['id']}", json={"role": "editor"}, headers=alice.h())
    assert r.status_code == 409 and r.json()["error"]["code"] == "last_admin"


def test_approval_requires_permission_regardless_of_ui(world, session_for, db):
    # T1-06: a post awaiting approval exists (inserted directly; the API cannot reach it yet because
    # schedulability validation is not implemented until later phases).
    client = world.clients["a"]
    p = _post_in(db, client, status="AWAITING_APPROVAL")
    bob = session_for(world.email("bob"), world.password)  # editor
    dave = session_for(world.email("dave"), world.password)  # viewer
    url = f"/api/clients/{client.id}/drafts/{p.id}/transitions"
    body = {"action": "approve", "expected_version": 1, "revision_no": 1}
    for s in (bob, dave):
        r = s.client.post(url, json=body, headers=s.h())
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    db.expire_all()
    fresh = db.get(ScheduledPost, p.id)
    assert fresh.status == "AWAITING_APPROVAL" and fresh.approved_revision_no is None
    # permission is checked before state: an editor learns nothing about a post they may not approve
    r = bob.client.post(f"/api/clients/{client.id}/drafts/{uuid.uuid4()}/transitions", json=body, headers=bob.h())
    assert r.status_code == 403


def test_viewer_is_read_only(world, session_for, db):
    dave = session_for(world.email("dave"), world.password)
    a = str(world.clients["a"].id)
    assert dave.create_draft(a, "nope").status_code == 403
    p = _post_in(db, world.clients["a"])
    assert dave.client.get(f"/api/clients/{a}/drafts/{p.id}").status_code == 200
    r = dave.client.patch(f"/api/clients/{a}/drafts/{p.id}", json={"caption": "x", "expected_revision": 1}, headers=dave.h())
    assert r.status_code == 403
    assert dave.client.get(f"/api/clients/{a}/audit-events").status_code == 403


def test_changed_membership_takes_effect_on_next_request(world, session_for, db):
    bob = session_for(world.email("bob"), world.password)
    a = str(world.clients["a"].id)
    assert bob.create_draft(a, "ok").status_code == 201
    db.execute(update(Membership).where(Membership.user_id == world.users["bob"].id).values(role="viewer"))
    db.commit()
    assert bob.create_draft(a, "now denied").status_code == 403
    db.execute(Membership.__table__.delete().where(Membership.user_id == world.users["bob"].id))
    db.commit()
    assert bob.client.get(f"/api/clients/{a}/drafts").status_code == 404
