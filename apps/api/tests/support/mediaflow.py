"""Drive the real media routes the way the browser does: presign -> PUT -> complete -> (worker) -> status."""

from __future__ import annotations

import uuid
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from flipos_instagram.media import worker


def rel(url: str) -> str:
    u = urlsplit(url)
    return u.path + ("?" + u.query if u.query else "")


def start(s, cid, *, size: int, content_type: str, purpose: str, filename: str = "file"):
    return s.client.post(f"/api/clients/{cid}/media/uploads", headers=s.h(),
                         json={"filename": filename, "content_type": content_type, "size": size, "purpose": purpose})


def put(client: TestClient, instructions: dict, data: bytes, **headers):
    h = dict(instructions["headers"])
    h.update(headers)
    return client.put(rel(instructions["url"]), content=data, headers=h)


def complete(s, cid, upload_id):
    return s.client.post(f"/api/clients/{cid}/media/uploads/{upload_id}/complete", headers=s.h())


def status(s, cid, upload_id):
    return s.client.get(f"/api/clients/{cid}/media/uploads/{upload_id}")


def drain() -> list[str]:
    results = []
    while (r := worker.process_one("test-worker")) is not None:
        results.append(r)
    return results


def upload(s, cid, data: bytes, content_type: str, purpose: str = "CAROUSEL", filename: str = "file") -> dict:
    """Full flow; returns the final upload status JSON (READY with asset, or REJECTED with error)."""
    r = start(s, cid, size=len(data), content_type=content_type, purpose=purpose, filename=filename)
    assert r.status_code == 201, r.text
    up = r.json()
    p = put(TestClient(s.client.app, base_url="http://localhost:3000"), up["put"], data)  # no cookies needed
    assert p.status_code == 200, p.text
    c = complete(s, cid, up["upload_id"])
    assert c.status_code == 200, c.text
    assert c.json()["status"] in ("RECEIVED", "REJECTED"), c.json()
    drain()
    return status(s, cid, up["upload_id"]).json()


def asset_id(s, cid, data: bytes, content_type: str, purpose: str = "CAROUSEL") -> str:
    out = upload(s, cid, data, content_type, purpose)
    assert out["status"] == "READY", out
    return out["asset"]["id"]


def create_draft(s, cid, *, caption="hello", fmt=None, media=None, key=None):
    body: dict = {"caption": caption}
    if fmt is not None:
        body["format"] = fmt
    if media is not None:
        body["media"] = media
    return s.client.post(f"/api/clients/{cid}/drafts", json=body, headers=s.h(key or uuid.uuid4().hex))
