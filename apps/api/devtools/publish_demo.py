"""Prompt 6 isolated publishing demo driver (scripts/e2e-publish.sh). DEV TOOL ONLY: runs inside the api
container of the ISOLATED Compose project, talks to the API over HTTP exactly like a client would, to the
LOCAL simulator for its synthetic consent page, and to the simulator's own admin ledger for the remote
counts. Never imported by the application. Nothing here can reach Instagram.

  setup                    connect the simulated account, upload real assets, schedule IMAGE, REELS, STORIES, CAROUSEL
  fault commit_then_drop   arm one simulator fault on the publish endpoint
  wait STATUS[,STATUS] [--any]   wait until all (or any) demo post is in one of the statuses
  report                   invariants from the simulator ledger + the API; exit 1 if any is broken

State between steps is kept in /tmp/flipos-publish-demo.json inside the container (ids only).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from PIL import Image

API = "http://localhost:8000"
SIM = "http://meta-sim:8020"
STATE = Path("/tmp/flipos-publish-demo.json")
FORMATS = ("FEED_IMAGE", "REEL", "STORY", "CAROUSEL")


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


def _jpeg(seed: int) -> bytes:
    im = Image.new("RGB", (1080, 1080), (30 + seed * 40 % 200, 90, 60))
    for x in range(0, 1080, 40):
        im.paste((20, 20, 20), (x, 0, x + 8, 1080))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _video(w: int, h: int) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "v.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=size={w}x{h}:rate=30:duration=3.5", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=3.5", "-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(out)],
                       check=True, timeout=120)
        return out.read_bytes()


def _upload(c: httpx.Client, csrf: str, cid: str, data: bytes, ctype: str, purpose: str, name: str) -> str:
    up = c.post(f"/api/clients/{cid}/media/uploads", headers=_h(csrf), json={
        "filename": name, "content_type": ctype, "size": len(data), "purpose": purpose}).json()
    u = urlsplit(up["put"]["url"])
    httpx.put(API + u.path + ("?" + u.query if u.query else ""), content=data,
              headers=up["put"]["headers"], timeout=60).raise_for_status()
    c.post(f"/api/clients/{cid}/media/uploads/{up['upload_id']}/complete", headers=_h(csrf)).raise_for_status()
    for _ in range(180):
        st = c.get(f"/api/clients/{cid}/media/uploads/{up['upload_id']}").json()
        if st["status"] == "READY":
            return st["asset"]["id"]
        if st["status"] in ("REJECTED", "FAILED"):
            raise SystemExit(f"upload {name}: {st['status']}")
        time.sleep(1)
    raise SystemExit(f"upload {name} was not verified in time")


def setup(lead_s: int) -> None:
    c, csrf, me = _session()
    cid = next(m["client_id"] for m in me["memberships"] if m["slug"] == "acme-coffee-demo")
    conn = _connect(c, csrf, cid)
    img = _upload(c, csrf, cid, _jpeg(0), "image/jpeg", "FEED_IMAGE", "feed.jpg")
    story = _upload(c, csrf, cid, _jpeg(1), "image/jpeg", "STORY", "story.jpg")
    reel = _upload(c, csrf, cid, _video(540, 960), "video/mp4", "REEL", "reel.mp4")
    kids = [_upload(c, csrf, cid, _jpeg(2), "image/jpeg", "CAROUSEL", "c1.jpg"),
            _upload(c, csrf, cid, _video(960, 960), "video/mp4", "CAROUSEL", "c2.mp4"),
            _upload(c, csrf, cid, _jpeg(3), "image/jpeg", "CAROUSEL", "c3.jpg")]
    due = (datetime.now(UTC) + timedelta(seconds=lead_s + 60)).replace(second=0, microsecond=0)
    plan = [("FEED_IMAGE", "demo feed image", [img]), ("REEL", "demo reel", [reel]), ("STORY", "", [story]),
            ("CAROUSEL", "demo carousel", kids)]
    ids = {}
    for fmt, caption, media in plan:
        d = c.post(f"/api/clients/{cid}/drafts", headers=_h(csrf, True),
                   json={"caption": caption, "format": fmt, "media": media})
        d.raise_for_status()
        d = d.json()
        r = c.post(f"/api/clients/{cid}/drafts/{d['id']}/schedule", headers=_h(csrf, True), json={
            "expected_version": d["version"],
            "when": {"local_date": due.strftime("%Y-%m-%d"), "local_time": due.strftime("%H:%M"), "timezone": "UTC"},
            "destination": {"connection_id": conn["id"], "connection_generation": conn["generation"]}})
        if r.status_code != 200:
            raise SystemExit(f"schedule {fmt} failed: {r.status_code} {r.json()['error']['code']}")
        ids[fmt] = d["id"]
    STATE.write_text(json.dumps({"client_id": cid, "posts": ids, "due_utc": due.isoformat(),
                                 "assets": {"FEED_IMAGE": 1, "REEL": 1, "STORY": 1, "CAROUSEL": 3}}))
    print(json.dumps({"client": "acme-coffee-demo", "posts": ids, "due_utc": due.isoformat(),
                      "destination": f"@{conn['username']} (simulated, generation {conn['generation']})"}))


def _posts(c: httpx.Client) -> tuple[dict, dict[str, dict]]:
    st = json.loads(STATE.read_text())
    out = {}
    for fmt, p in st["posts"].items():
        r = c.get(f"/api/clients/{st['client_id']}/drafts/{p}")
        r.raise_for_status()
        out[fmt] = r.json()
    return st, out


def ledger() -> dict:
    r = httpx.get(f"{SIM}/sim/admin/publish/ledger", timeout=10)
    r.raise_for_status()
    return r.json()


def fault(mode: str) -> None:
    r = httpx.post(f"{SIM}/sim/admin/publish/faults", timeout=10,
                   json={"rules": [{"op": "publish", "mode": mode, "times": 1}]})
    r.raise_for_status()
    print(f"simulator fault armed: publish/{mode} x1")


def wait(statuses: set[str], timeout: float, any_: bool) -> None:
    c, _csrf, _ = _session()                                   # ONE session for every poll
    end = time.monotonic() + timeout
    while True:
        _st, posts = _posts(c)
        states = {f: p["status"] for f, p in posts.items()}
        led = ledger()["counters"]
        print(datetime.now(UTC).strftime("%H:%M:%S"), " ".join(f"{f}={s}" for f, s in states.items()),
              f"| simulator publish requests={led['requests']['publish']} committed={led['publications_committed']}",
              flush=True)
        ok = [s in statuses for s in states.values()]
        if (any(ok) if any_ else all(ok)):
            return
        if time.monotonic() > end:
            raise SystemExit(f"timed out waiting for {sorted(statuses)}")
        time.sleep(5)


def wait_commit(timeout: float) -> None:
    """Until the simulator itself reports a committed publication (its ledger, not our database)."""
    end = time.monotonic() + timeout
    while True:
        c = ledger()["counters"]
        print(datetime.now(UTC).strftime("%H:%M:%S"), f"simulator publish requests={c['requests']['publish']} "
              f"committed={c['publications_committed']}", flush=True)
        if c["publications_committed"] >= 1:
            return
        if time.monotonic() > end:
            raise SystemExit("timed out waiting for a committed publication")
        time.sleep(1)


def report() -> None:
    from sqlalchemy import text

    from flipos_instagram.db import get_engine
    c, _csrf, _ = _session()
    st, posts = _posts(c)
    ids = list(st["posts"].values())
    led = ledger()
    cnt = led["counters"]
    bad: list[str] = []
    with get_engine().connect() as db:
        parents = dict(db.execute(text("SELECT post_id::text, provider_container_id FROM publish_containers "
                                       "WHERE post_id = ANY(CAST(:i AS uuid[])) AND ordinal = 0 AND status = 'PUBLISHED'"),
                                  {"i": ids}).all())
        n_pub_actions = dict(db.execute(text("SELECT post_id::text, count(*) FROM dispatch_actions WHERE step = 'PUBLISH' "
                                             "AND post_id = ANY(CAST(:i AS uuid[])) GROUP BY 1"), {"i": ids}).all())
        n_intents = dict(db.execute(text("SELECT post_id::text, count(*) FROM publish_intents WHERE "
                                         "post_id = ANY(CAST(:i AS uuid[])) GROUP BY 1"), {"i": ids}).all())
        child_pub = db.execute(text("SELECT count(*) FROM publish_containers WHERE post_id = ANY(CAST(:i AS uuid[])) "
                                    "AND ordinal > 0 AND status = 'PUBLISHED'"), {"i": ids}).scalar_one()
    published = sorted(p["container"] for p in led["publications"])
    expect_parents = sorted(v.removeprefix("sim:") for v in parents.values())
    summary = {"publish_requests": cnt["requests"]["publish"], "publish_writes_accepted": cnt["publish_writes_accepted"],
               "publications_committed": cnt["publications_committed"], "containers_created": cnt["containers_created"],
               "create_requests": cnt["requests"]["create"], "media_fetches": cnt["media_fetches"],
               "media_fetch_failures": cnt["media_fetch_failures"], "status_reads": cnt["requests"]["status"],
               "quota_reads": cnt["requests"]["quota"]}
    print(json.dumps(summary))
    if (cnt["requests"]["publish"], cnt["publications_committed"]) != (4, 4):
        bad.append(f"expected exactly 4 publish requests and 4 committed effects, got {summary}")
    if cnt["media_fetches"] != 6 or cnt["media_fetch_failures"] != 0:
        bad.append("expected 6 successful media fetches (1+1+1+3) and 0 failures")
    if published != expect_parents or len(set(published)) != 4:
        bad.append("the simulator's publications are not exactly the four parent containers")
    if child_pub:
        bad.append("a child container was published")
    for fmt, p in posts.items():
        d = p["dispatch"]
        line = {"format": fmt, "status": p["status"], "label": d["label"], "tone": d["tone"],
                "media_id": d.get("provider_media_id"), "stage": d.get("publish_stage")}
        print(json.dumps(line))
        pid = p["id"]
        if p["status"] != "PUBLISHED":
            bad.append(f"{fmt}: status {p['status']}")
            continue
        if not d["label"].startswith("Published in simulation") or d["tone"] != "success":
            bad.append(f"{fmt}: label is not the simulation label")
        if not (d.get("provider_media_id") or "").startswith("sim:"):
            bad.append(f"{fmt}: no simulator-namespaced media id")
        if datetime.fromisoformat(d["published_at"]) < datetime.fromisoformat(d["due_at"]):
            bad.append(f"{fmt}: published before the due instant")
        if n_pub_actions.get(pid) != 1 or n_intents.get(pid) != 1:
            bad.append(f"{fmt}: expected one PUBLISH action and one intent, got "
                       f"{n_pub_actions.get(pid)}/{n_intents.get(pid)}")
    if bad:
        print("REPORT FAIL", bad, file=sys.stderr)
        raise SystemExit(1)
    print(f"REPORT OK: 4 posts, 4 publish requests, 4 committed simulated publications (due {st['due_utc']})")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--lead", type=int, default=300, help="the project's SCHEDULE_MIN_LEAD_SECONDS")
    f = sub.add_parser("fault")
    f.add_argument("mode")
    w = sub.add_parser("wait")
    w.add_argument("status")
    w.add_argument("--timeout", type=float, default=900)
    w.add_argument("--any", action="store_true")
    wc = sub.add_parser("wait-commit")
    wc.add_argument("--timeout", type=float, default=900)
    sub.add_parser("report")
    a = ap.parse_args()
    if a.cmd == "setup":
        setup(a.lead)
    elif a.cmd == "fault":
        fault(a.mode)
    elif a.cmd == "wait-commit":
        wait_commit(a.timeout)
    elif a.cmd == "wait":
        wait(set(a.status.split(",")), a.timeout, a.any)
    else:
        report()


if __name__ == "__main__":
    main()
