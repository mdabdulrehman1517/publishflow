from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass, field

from fastapi.testclient import TestClient

from flipos_instagram.models import ClientAccount, InstagramConnection, Membership, UploadAsset, User
from flipos_instagram.security import hash_password


@dataclass
class Session:
    client: TestClient
    csrf: str
    info: dict

    def h(self, key: str | None = None) -> dict:
        h = {"X-CSRF-Token": self.csrf}
        if key:
            h["Idempotency-Key"] = key
        return h

    def create_draft(self, client_id, caption="hello", key=None):
        return self.client.post(
            f"/api/clients/{client_id}/drafts", json={"caption": caption},
            headers=self.h(key or uuid.uuid4().hex),
        )


@dataclass
class World:
    password: str
    users: dict = field(default_factory=dict)  # name -> User
    clients: dict = field(default_factory=dict)  # name -> ClientAccount
    conns: dict = field(default_factory=dict)  # client name -> InstagramConnection

    def email(self, name: str) -> str:
        return self.users[name].email


def add_user(db, name: str, password: str) -> User:
    u = User(email=f"{name}@example.test", display_name=name, password_hash=hash_password(password))
    db.add(u)
    db.flush()
    return u


def add_client(db, slug: str, tz="UTC", approval=False) -> ClientAccount:
    c = ClientAccount(slug=slug, name=slug.title(), timezone=tz, requires_approval=approval)
    db.add(c)
    db.flush()
    return c


def add_member(db, user, client, role) -> Membership:
    m = Membership(user_id=user.id, client_id=client.id, role=role)
    db.add(m)
    db.flush()
    return m


def add_connection(db, client) -> InstagramConnection:
    c = InstagramConnection(client_id=client.id, provider_account_id=f"synthetic-{uuid.uuid4().hex[:8]}",
                            status="SYNTHETIC")
    db.add(c)
    db.flush()
    return c


def add_asset(db, client) -> UploadAsset:
    a = UploadAsset(client_id=client.id, kind="IMAGE", content_type="image/jpeg", byte_size=10,
                    sha256="a" * 64, storage_key=f"k/{uuid.uuid4().hex}")
    db.add(a)
    db.flush()
    return a


def build_world(db) -> World:
    pw = secrets.token_urlsafe(16)
    w = World(password=pw)
    for n in ("alice", "bob", "carol", "dave"):
        w.users[n] = add_user(db, n, pw)
    w.clients["a"] = add_client(db, "client-a")
    w.clients["b"] = add_client(db, "client-b", approval=True)
    add_member(db, w.users["alice"], w.clients["a"], "admin")
    add_member(db, w.users["bob"], w.clients["a"], "editor")
    add_member(db, w.users["dave"], w.clients["a"], "viewer")
    add_member(db, w.users["carol"], w.clients["b"], "admin")
    for k in ("a", "b"):
        w.conns[k] = add_connection(db, w.clients[k])
    db.commit()
    return w
