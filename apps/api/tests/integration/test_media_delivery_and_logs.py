"""Prompt 3: delivery contract (fake clock + fake fetcher), R2 misconfiguration through the API, and log
redaction checked on REAL formatted uvicorn access lines."""

from __future__ import annotations

import logging
import socket
import threading
import time
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from flipos_instagram.db import get_sessionmaker
from flipos_instagram.media import clock, delivery
from flipos_instagram.media import storage as st
from flipos_instagram.settings import get_settings
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf


def _cid(world, k="a"):
    return str(world.clients[k].id)


def _local_fetcher(app):
    c = TestClient(app, base_url="http://localhost:3000")

    def fetch(url, headers):
        r = c.get(mf.rel(url), headers=headers, follow_redirects=False)
        return delivery.FetchResponse(r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content)

    return fetch


def _ready_asset(world, session_for):
    s = session_for(world.email("bob"), world.password)
    cid = _cid(world)
    return s, cid, mf.asset_id(s, cid, fx.jpeg(1080, 1080), "image/jpeg")


def test_delivery_grant_is_fresh_and_serves_the_verified_bytes(world, session_for, monkeypatch):
    # T3-05
    s, _, aid = _ready_asset(world, session_for)
    storage, hosts = st.get_storage(), ["localhost"]
    with get_sessionmaker()() as db:
        g1 = delivery.issue(db, storage, client_id=world.clients["a"].id, asset_id=aid, ttl_seconds=600)
    delivery.check(g1, _local_fetcher(s.client.app), approved_hosts=hosts)
    assert (g1.expires_at - g1.issued_at) == timedelta(seconds=600)

    real = clock.now
    monkeypatch.setattr(clock, "now", lambda: real() + timedelta(days=30))  # prepared a month later
    with pytest.raises(delivery.DeliveryError) as e:
        delivery.check(g1, _local_fetcher(s.client.app), approved_hosts=hosts)
    assert e.value.code == "delivery_expired"
    raw = TestClient(s.client.app, base_url="http://localhost:3000").get(mf.rel(g1.url))
    assert raw.status_code == 403  # the server enforces expiry too
    with get_sessionmaker()() as db:
        g2 = delivery.issue(db, storage, client_id=world.clients["a"].id, asset_id=aid)  # fresh at prep time
    assert g2.url != g1.url and g2.issued_at > g1.issued_at
    delivery.check(g2, _local_fetcher(s.client.app), approved_hosts=hosts)

    with get_sessionmaker()() as db, pytest.raises(delivery.DeliveryError) as e:
        delivery.issue(db, storage, client_id=world.clients["b"].id, asset_id=aid)  # other client
    assert e.value.code == "asset_unavailable"


@pytest.mark.parametrize(("name", "code"), [
    ("html", "delivery_html_response"), ("redirect", "delivery_redirect_unapproved"),
    ("missing", "delivery_not_found"), ("denied", "delivery_access_denied"),
    ("bytes", "delivery_bytes_mismatch"), ("type", "delivery_wrong_type"), ("norange", "delivery_range_unsupported"),
    ("down", "delivery_unreachable"),
])
def test_delivery_failures_stop_before_publishing(world, session_for, name, code):
    # T3-06: every failure is a named, actionable error.
    s, _, aid = _ready_asset(world, session_for)
    with get_sessionmaker()() as db:
        g = delivery.issue(db, st.get_storage(), client_id=world.clients["a"].id, asset_id=aid)
    good = _local_fetcher(s.client.app)

    def fake(url, headers):
        r = good(url, headers)
        if name == "html":
            return delivery.FetchResponse(200, {"content-type": "text/html"}, b"<!doctype html><p>login</p>")
        if name == "redirect":
            return delivery.FetchResponse(302, {"location": "https://evil.example/x"})
        if name == "missing":
            return delivery.FetchResponse(404, {})
        if name == "denied":
            return delivery.FetchResponse(403, {})
        if name == "bytes":
            return delivery.FetchResponse(200, r.headers, r.body[:-1] + b"\0")
        if name == "type":
            return delivery.FetchResponse(200, {**r.headers, "content-type": "application/octet-stream"}, r.body)
        if name == "norange":
            return delivery.FetchResponse(200, r.headers, r.body)
        raise OSError("unreachable")

    with pytest.raises(delivery.DeliveryError) as e:
        delivery.check(g, fake, approved_hosts=["localhost"])
    assert e.value.code == code and e.value.message and e.value.remedy


def test_r2_misconfiguration_is_reported_and_drafts_still_work(world, session_for, monkeypatch):
    # T3-19 (API half): no silent fallback to local storage.
    s = session_for(world.email("bob"), world.password)
    monkeypatch.setattr(get_settings(), "storage_backend", "r2")
    r = mf.start(s, _cid(world), size=100, content_type="image/jpeg", purpose="FEED_IMAGE")
    assert r.status_code == 503 and r.json()["error"]["code"] == "storage_unavailable"
    assert s.client.get(f"/api/clients/{_cid(world)}/media/capabilities").json()["uploads_enabled"] is False
    assert s.create_draft(_cid(world), "still fine").status_code == 201


def test_missing_signing_key_fails_closed(world, session_for, monkeypatch):
    s = session_for(world.email("bob"), world.password)
    monkeypatch.setattr(get_settings(), "media_signing_key", None)
    r = mf.start(s, _cid(world), size=100, content_type="image/jpeg", purpose="FEED_IMAGE")
    assert r.status_code == 503 and "MEDIA_SIGNING_KEY" in r.json()["error"]["message"]


# --- T3-16: real uvicorn, real access formatter -----------------------------------------------------
class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        from uvicorn.logging import AccessFormatter

        self.setFormatter(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False))
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(self.format(record))


def _free_port() -> int:
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


def test_real_access_log_lines_exist_and_exclude_capabilities_and_secrets(world, session_for, monkeypatch, caplog):
    import uvicorn
    from pydantic import SecretStr

    from flipos_instagram.main import app

    fake_r2_secret = "r2SECRETsyntheticFIXTURE0123456789abcdef"  # credential-like fixture
    monkeypatch.setattr(get_settings(), "r2_secret_access_key", SecretStr(fake_r2_secret))
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info", lifespan="on"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    cap = _Capture()
    logging.getLogger("uvicorn.access").addHandler(cap)
    try:
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=base) as c:
            login = c.post("/api/auth/login", json={"email": world.email("bob"), "password": world.password},
                           headers={"Origin": "http://localhost:3000"})
            csrf = login.json()["csrf_token"]
            h = {"X-CSRF-Token": csrf, "Origin": "http://localhost:3000"}
            data = fx.jpeg(1080, 1080)
            up = c.post(f"/api/clients/{_cid(world)}/media/uploads", headers=h,
                        json={"filename": "photo.jpg", "content_type": "image/jpeg", "size": len(data),
                              "purpose": "FEED_IMAGE"}).json()
            sig = up["put"]["headers"]["X-Upload-Signature"]
            put = c.put(mf.rel(up["put"]["url"]), content=data, headers=up["put"]["headers"])
            assert put.status_code == 200
            done = c.post(f"/api/clients/{_cid(world)}/media/uploads/{up['upload_id']}/complete", headers=h)
            ui_text = login.text + str(up) + done.text
    finally:
        server.should_exit = True
        t.join(timeout=10)
        logging.getLogger("uvicorn.access").removeHandler(cap)
    text = "\n".join(cap.lines) + "\n" + caplog.text
    put_lines = [ln for ln in cap.lines if f"/api/media/uploads/{up['upload_id']}/content" in ln]
    assert put_lines and '/content HTTP/1.1" 200' in put_lines[0]  # real formatted line, no query at all
    assert any("/media/uploads" in ln and "201" in ln for ln in cap.lines)
    signing_key = get_settings().media_signing_key.get_secret_value()
    for secret in (sig, signing_key, fake_r2_secret, world.password):
        assert secret not in text, "secret in logs"
    for secret in (signing_key, fake_r2_secret):
        assert secret not in ui_text, "secret in an API response"
