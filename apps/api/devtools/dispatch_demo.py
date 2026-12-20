"""Prompt 5 isolated dispatch demo driver (scripts/e2e-dispatch.sh). DEV TOOL ONLY: runs inside the api
container of the ISOLATED Compose project, talks to the API over HTTP exactly like a client would, and to
the LOCAL simulator for the synthetic consent page. Never imported by the application.

  python devtools/dispatch_demo.py setup --posts 3     connect the simulated account, upload, schedule
  python devtools/dispatch_demo.py wait AWAITING_PUBLISHER --timeout 600
  python devtools/dispatch_demo.py report              invariants; exit 1 if any is broken

State between steps is kept in /tmp/flipos-dispatch-demo.json inside the container (ids only).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from PIL import Image

API = "http://localhost:8000"
SIM = "http://meta-sim:8020"
STATE = Path("/tmp/flipos-dispatch-demo.json")


def _session() -> tuple[httpx.Client, str, dict]:
    c = httpx.Client(base_url=API, timeout=30)
    r = c.post("/api/auth/login", json={"email": os.environ["LOCAL_USER_EMAIL"],
                                        "password": os.environ["LOCAL_USER_PASSWORD"]})
    r.raise_for_status()
    return c, r.json()["csrf_token"], r.json()


def _h(csrf: str, key: bool = False) -> dict:
    h = {"X-CSRF-Token": csrf}
    if key:
        h["Idempotency-Key"] = uuid.uuid4().hex
    return h


def _connect(c: httpx.Client, csrf: str, cid: str) -> dict:
    st = c.get(f"/api/clients/{cid}/instagram").json()
    if st.get("state") == "connected" and st["connection"]["simulated"]:
        return st["connection"]
    auth = c.post(f"/api/clients/{cid}/instagram/connect", json={}, headers=_h(csrf)).json()["authorize_url"]
    q = {k: v[0] for k, v in parse_qs(urlsplit(auth).query).items()}
    sim = httpx.Client(base_url=SIM, timeout=30)
    assert "SIMULATED provider" in sim.get(urlsplit(auth).path + "?" + urlsplit(auth).query).text
    form = [(k, q[k]) for k in ("client_id", "redirect_uri", "state", "scope", "code_challenge",
                                "code_challenge_method")]
    form += [("person", "avery"), ("decision", "allow")] + [("granted", s) for s in q["scope"].split(",")]
    r = sim.post("/dialog/oauth/decide", content=urlencode(form), follow_redirects=False,
                 headers={"content-type": "application/x-www-form-urlencoded"})
    cb = urlsplit(r.headers["location"])
    r = c.get(cb.path + "?" + cb.query, follow_redirects=False)
    assert r.status_code == 303, r.status_code
    st = c.get(f"/api/clients/{cid}/instagram").json()
    handle = next(x["handle"] for x in st["selection"]["candidates"] if x["username"] == "acme_roastery_sim")
    r = c.post(f"/api/clients/{cid}/instagram/attempts/{st['selection']['attempt_id']}/select",
               json={"handle": handle, "confirm_replace": False}, headers=_h(csrf))
    r.raise_for_status()
    return r.json()["connection"]


def _jpeg() -> bytes:
    im = Image.new("RGB", (1080, 1080), (30, 90, 60))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _upload(c: httpx.Client, csrf: str, cid: str) -> str:
    data = _jpeg()
    up = c.post(f"/api/clients/{cid}/media/uploads", headers=_h(csrf), json={
        "filename": "demo.jpg", "content_type": "image/jpeg", "size": len(data), "purpose": "FEED_IMAGE"}).json()
    u = urlsplit(up["put"]["url"])
    httpx.put(API + u.path + ("?" + u.query if u.query else ""), content=data,
              headers=up["put"]["headers"], timeout=30).raise_for_status()
    c.post(f"/api/clients/{cid}/media/uploads/{up['upload_id']}/complete", headers=_h(csrf)).raise_for_status()
    for _ in range(120):
        st = c.get(f"/api/clients/{cid}/media/uploads/{up['upload_id']}").json()
        if st["status"] == "READY":
            return st["asset"]["id"]
        if st["status"] in ("REJECTED", "FAILED"):
            raise SystemExit(f"upload {st['status']}")
        time.sleep(1)
    raise SystemExit("upload was not verified in time")


def setup(n: int, lead_s: int) -> None:
    c, csrf, me = _session()
    cid = next(m["client_id"] for m in me["memberships"] if m["slug"] == "acme-coffee-demo")
    conn = _connect(c, csrf, cid)
    asset = _upload(c, csrf, cid)
    due = (datetime.now(UTC) + timedelta(seconds=lead_s + 60)).replace(second=0, microsecond=0)
    ids = []
    for i in range(n):
        d = c.post(f"/api/clients/{cid}/drafts", headers=_h(csrf, True),
                   json={"caption": f"dispatch demo {i}", "format": "FEED_IMAGE", "media": [asset]}).json()
        r = c.post(f"/api/clients/{cid}/drafts/{d['id']}/schedule", headers=_h(csrf, True), json={
            "expected_version": d["version"],
            "when": {"local_date": due.strftime("%Y-%m-%d"), "local_time": due.strftime("%H:%M"), "timezone": "UTC"},
            "destination": {"connection_id": conn["id"], "connection_generation": conn["generation"]}})
        if r.status_code != 200:
            raise SystemExit(f"schedule failed: {r.status_code} {r.json()['error']['code']}")
        ids.append(d["id"])
    STATE.write_text(json.dumps({"client_id": cid, "post_ids": ids, "due_utc": due.isoformat()}))
    print(json.dumps({"client": "acme-coffee-demo", "posts": len(ids), "due_utc": due.isoformat(),
                      "destination": f"@{conn['username']} (simulated, generation {conn['generation']})"}))


def _posts(c: httpx.Client) -> tuple[dict, list[dict]]:
    """Read through ONE logged-in session (logging in per poll would trip the login rate limit)."""
    st = json.loads(STATE.read_text())
    out = []
    for p in st["post_ids"]:
        r = c.get(f"/api/clients/{st['client_id']}/drafts/{p}")
        r.raise_for_status()
        out.append(r.json())
    return st, out


def wait(status: str, timeout: float) -> None:
    c, _csrf, _ = _session()
    end = time.monotonic() + timeout
    while True:
        _st, posts = _posts(c)
        states = [p["status"] for p in posts]
        print(datetime.now(UTC).strftime("%H:%M:%S"), " ".join(states), flush=True)
        if all(s == status for s in states):
            return
        if time.monotonic() > end:
            raise SystemExit(f"timed out waiting for {status}")
        time.sleep(5)


def sent(timeout: float) -> None:
    """Wait until every demo post's PREPARE message has been handed to the broker (outbox SENT)."""
    from sqlalchemy import text

    from flipos_instagram.db import get_engine
    ids = json.loads(STATE.read_text())["post_ids"]
    end = time.monotonic() + timeout
    while True:
        with get_engine().connect() as c:
            n = c.execute(text("SELECT count(DISTINCT a.post_id) FROM dispatch_outbox o JOIN dispatch_actions a "
                               "ON a.id = o.action_id WHERE o.status = 'SENT' AND a.step = 'PREPARE' "
                               "AND a.post_id = ANY(CAST(:ids AS uuid[]))"), {"ids": ids}).scalar_one()
        print(datetime.now(UTC).strftime("%H:%M:%S"), f"prepare messages in the broker: {n}/{len(ids)}", flush=True)
        if n == len(ids):
            return
        if time.monotonic() > end:
            raise SystemExit("timed out waiting for the relay")
        time.sleep(3)


def _exactly_once(ids: list[str]) -> list[str]:
    from sqlalchemy import text

    from flipos_instagram.db import get_engine
    with get_engine().connect() as c:
        rows = c.execute(text("SELECT post_id::text, step, count(*) FROM dispatch_executions "
                              "WHERE post_id = ANY(CAST(:ids AS uuid[])) GROUP BY 1, 2"), {"ids": ids}).all()
        seqs = dict(c.execute(text("SELECT post_id::text, max(delivery_seq) FROM dispatch_actions "
                                   "WHERE post_id = ANY(CAST(:ids AS uuid[])) AND step = 'PREPARE' GROUP BY 1"),
                              {"ids": ids}).all())
    got = {(p, s): n for p, s, n in rows}
    print(json.dumps({"executions": {f"{p[:8]}:{s}": n for (p, s), n in sorted(got.items())},
                      "prepare_delivery_seq": {p[:8]: n for p, n in sorted(seqs.items())}}))
    bad = [f"{p}: {s} executed {got.get((p, s), 0)} time(s)" for p in ids for s in ("PREPARE", "HANDOFF")
           if got.get((p, s), 0) != 1]
    # The first PREPARE messages were lost with Redis: success needs a watchdog re-arm (delivery_seq >= 2).
    bad += [f"{p}: prepare was never re-armed" for p in ids if (seqs.get(p) or 0) < 2]
    return bad


def report() -> None:
    st, posts = _posts(_session()[0])
    bad = _exactly_once(st["post_ids"])
    for p in posts:
        d = p["dispatch"]
        line = {"post": p["id"][:8], "status": p["status"], "label": d["label"], "tone": d["tone"],
                "due": d["due_at"], "prepared": d["prepared_at"], "handed_off": d["handed_off_at"],
                "last_error": d["last_error_code"]}
        print(json.dumps(line))
        if p["status"] != "AWAITING_PUBLISHER":
            bad.append(f"{p['id']}: status {p['status']}")
            continue
        due, prep, hand = (datetime.fromisoformat(d[k]) for k in ("due_at", "prepared_at", "handed_off_at"))
        if not prep < due <= hand:
            bad.append(f"{p['id']}: times out of order")
        if not d["dispatcher_enabled"]:
            bad.append(f"{p['id']}: the API reports the dispatcher as off")
        if d["tone"] not in ("neutral", "info") or "not published" not in d["label"] or not d["simulated"]:
            bad.append(f"{p['id']}: label could be read as published")
    if bad:
        print("REPORT FAIL", bad, file=sys.stderr)
        raise SystemExit(1)
    print(f"REPORT OK: {len(posts)} post(s) prepared locally before {st['due_utc']} and handed off at or after it")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--posts", type=int, default=3)
    s.add_argument("--lead", type=int, default=60, help="API's SCHEDULE_MIN_LEAD_SECONDS in this project")
    w = sub.add_parser("wait")
    w.add_argument("status")
    w.add_argument("--timeout", type=float, default=600)
    s2 = sub.add_parser("sent")
    s2.add_argument("--timeout", type=float, default=600)
    sub.add_parser("report")
    a = ap.parse_args()
    if a.cmd == "setup":
        setup(a.posts, a.lead)
    elif a.cmd == "wait":
        wait(a.status, a.timeout)
    elif a.cmd == "sent":
        sent(a.timeout)
    else:
        report()


if __name__ == "__main__":
    main()
