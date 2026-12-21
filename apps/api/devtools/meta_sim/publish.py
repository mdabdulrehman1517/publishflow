"""LOCAL simulator: content-publishing endpoints (Prompt 6). Synthetic, NOT Meta.

Shape (provisional Facebook-Login style, under ``/sim-graph/<version>``):
  POST /{ig_user_id}/media                    -> {"id"}       create a container (fetches the media URL)
  GET  /{container_id}?fields=status_code,id  -> {"status_code", "id"}  (+ ``sim_media_id``: SIMULATOR-ONLY
                                                 test aid, returned only when asked for; not a Meta field)
  POST /{ig_user_id}/media_publish            -> {"id"}       publish ``creation_id``
  GET  /{ig_user_id}/content_publishing_limit -> {"data": [{"quota_usage", "config": {"quota_total", "quota_duration"}}]}

Independent, DURABLE test state (``SIM_STATE_FILE``; survives application worker restarts): containers,
publications, and three separate counters per operation: requests RECEIVED, publish writes ACCEPTED and
simulated publication EFFECTS committed. Nothing here is idempotent: publishing the same container twice
creates two publications (Meta documents no idempotency for media_publish, so the fake invents none and a
duplicate send is visible instead of hidden).

The simulator really fetches ``image_url``/``video_url``: only from the exact allowlisted origin
(``SIM_MEDIA_ORIGIN``), no redirects, streamed and hashed, bounded by size and time. Only the origin and
path are recorded, never the query (the capability signature).

Fault rules (admin, fixture/isolated use only) are matched per operation, in order, and decremented:
  {"op": "create"|"status"|"publish"|"quota", "mode": ..., "nth": k (optional), "times": n (0 = unlimited),
   "account": id (optional; create/quota/publish)}
create: drop_response (commit, then drop the connection), error_status (container fails processing),
        rate_limit, revoked, malformed, outage (503, nothing committed), delay:<s>, expire
status: outage, rate_limit, malformed, unknown_status, expire, hide_media_id
publish: commit_then_drop, commit_then_500, commit_then_malformed, reject (nothing committed), rate_limit,
         revoked, outage (503, nothing committed)
quota: outage, shape_changed
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

ID_BASE = 17_900_000_000_000
MAX_LOG = 5000


class SimulatedDrop(ConnectionResetError):
    """Raised mid-response: the server aborts the connection after committing the effect."""


def _now() -> float:
    return time.time()


class Ledger:
    def __init__(self, path: str | None) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.doc = self._load()

    @staticmethod
    def blank() -> dict:
        return {"seq": 0, "containers": {}, "publications": [], "faults": [], "quota": {}, "log": [],
                "counters": {"requests": {"create": 0, "status": 0, "publish": 0, "quota": 0},
                             "publish_writes_accepted": 0, "publications_committed": 0, "containers_created": 0,
                             "media_fetches": 0, "media_fetch_failures": 0}}

    def _load(self) -> dict:
        if self.path and os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        return self.blank()

    def save(self) -> None:
        if not self.path:
            return
        d = os.path.dirname(self.path) or "."
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".ledger-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.doc, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)     # atomic: a crash leaves the old or the new ledger, never half

    def reset(self) -> None:
        with self.lock:
            self.doc = self.blank()
            self.save()

    def next_id(self) -> str:
        self.doc["seq"] += 1
        return str(ID_BASE + self.doc["seq"])

    def fault(self, op: str, account: str | None = None) -> str | None:
        """First matching rule for this operation; decrements it. ``nth`` counts this op's requests; an
        optional ``account`` limits a rule to one simulated account (create, quota and publish only)."""
        n = self.doc["counters"]["requests"][op]
        for rule in self.doc["faults"]:
            if rule.get("op") != op or rule.get("times", 0) < 0:
                continue
            if rule.get("account") is not None and str(rule["account"]) != account:
                continue
            if rule.get("nth") is not None and int(rule["nth"]) != n:
                continue
            t = int(rule.get("times") or 0)
            if t > 0:
                rule["times"] = t - 1 if t > 1 else -1
            return str(rule["mode"])
        return None

    def log(self, op: str, **kw) -> None:
        self.doc["log"].append({"op": op, "at": round(_now(), 3), **kw})
        del self.doc["log"][:-MAX_LOG]


def _err(status: int, code: int, sub: int | None = None) -> JSONResponse:
    e = {"message": "simulated error", "type": "OAuthException" if code == 190 else "SimException", "code": code}
    if sub is not None:
        e["error_subcode"] = sub
    return JSONResponse({"error": e}, status_code=status)


def _dropping(body: bytes) -> StreamingResponse:
    async def gen():
        yield body[: max(1, len(body) // 2)]
        raise SimulatedDrop("simulated connection drop after commit")
    return StreamingResponse(gen(), media_type="application/json")


def _fetch_media(url: str, http_factory, max_bytes: int, timeout: float) -> dict:
    """Stream the media URL from the allowlisted origin, hashing as it arrives."""
    origin = os.environ.get("SIM_MEDIA_ORIGIN", "")
    u = urlsplit(url)
    o = urlsplit(origin)
    if not origin or (u.scheme, u.hostname, u.port) != (o.scheme, o.hostname, o.port):
        return {"ok": False, "reason": "origin_not_allowed", "origin": f"{u.scheme}://{u.hostname}:{u.port}"}
    started, h, total, ctype = _now(), hashlib.sha256(), 0, None
    try:
        with http_factory() as http, http.stream("GET", url, follow_redirects=False) as r:
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            if r.status_code != 200:
                return {"ok": False, "reason": f"http_{r.status_code}", "path": u.path}
            if ctype.startswith("text/html"):
                return {"ok": False, "reason": "html", "path": u.path}
            for chunk in r.iter_bytes(256 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    return {"ok": False, "reason": "too_large", "path": u.path}
                if _now() - started > timeout:
                    return {"ok": False, "reason": "too_slow", "path": u.path}
                h.update(chunk)
    except Exception as e:  # any transport failure is a fetch failure
        return {"ok": False, "reason": f"unreachable:{type(e).__name__}", "path": u.path}
    return {"ok": True, "path": u.path, "bytes": total, "sha256": h.hexdigest(), "content_type": ctype}


def register(app: FastAPI, st, auth, people: dict) -> None:
    """``auth(request)`` -> (grant, error_response) from the OAuth part of the simulator."""
    ledger: Ledger = Ledger(os.environ.get("SIM_STATE_FILE") or None)
    st.ledger = ledger
    if not hasattr(st, "http_factory"):
        import httpx
        st.http_factory = lambda: httpx.Client(timeout=httpx.Timeout(5.0, read=10.0), follow_redirects=False,
                                               trust_env=False)
    version = os.environ.get("SIM_GRAPH_VERSION", "v27.0")
    base = f"/sim-graph/{version}"
    admin_on = os.environ.get("SIM_ADMIN_CONTROLS", "false").lower() == "true"

    def _accounts_of(grant) -> set[str]:
        return {(p.get("ig") or {}).get("id") for p in people[grant.person]["pages"] if p.get("ig")} - {None}

    def _delay(kind: str) -> float:
        if kind in ("REELS", "VIDEO") or kind == "STORIES_VIDEO":
            return float(os.environ.get("SIM_VIDEO_PROCESSING_SECONDS", "2"))
        return float(os.environ.get("SIM_IMAGE_PROCESSING_SECONDS", "0"))

    def _status_of(c: dict) -> str:
        if c["status"] in ("ERROR", "PUBLISHED"):
            return c["status"]
        if _now() >= c["expires_at"]:
            return "EXPIRED"
        return "FINISHED" if _now() >= c["ready_at"] else "IN_PROGRESS"

    def _quota_cfg(account: str) -> dict:
        q = ledger.doc["quota"].get(account) or {}
        return {"total": int(q.get("total", os.environ.get("SIM_QUOTA_TOTAL", "25"))),
                "duration": int(q.get("duration", 86400)), "external": int(q.get("external_usage", 0))}

    def _usage(account: str) -> int:
        cfg = _quota_cfg(account)
        since = _now() - cfg["duration"]
        return cfg["external"] + sum(1 for p in ledger.doc["publications"]
                                     if p["account"] == account and p["at"] >= since)

    async def _form(request: Request) -> dict:
        return {k: v[0] for k, v in parse_qs((await request.body()).decode(), keep_blank_values=True).items()}

    @app.post(base + "/{account}/media")
    async def create(account: str, request: Request):
        form = await _form(request)
        with ledger.lock:
            ledger.doc["counters"]["requests"]["create"] += 1
            fault = ledger.fault("create", account)
            kw = {k: form[k] for k in ("media_type", "is_carousel_item", "children") if k in form}
            ledger.log("create", account=account, params=sorted(form), fault=fault,
                       caption_sha256=hashlib.sha256(form["caption"].encode()).hexdigest() if "caption" in form else None,
                       **kw)
            ledger.save()
        grant, bad = auth(request)
        if bad:
            return bad
        if account not in _accounts_of(grant):
            return _err(400, 100)
        if fault == "outage":
            return JSONResponse({"error": {"message": "unavailable", "code": 2}}, status_code=503)
        if fault == "rate_limit":
            return _err(400, 4)
        if fault == "revoked":
            return _err(401, 190)
        mt = form.get("media_type") or "IMAGE"
        item = form.get("is_carousel_item") == "true"
        url = form.get("video_url") or form.get("image_url")
        if mt == "CAROUSEL":
            kids = [k for k in form.get("children", "").split(",") if k]
            with ledger.lock:
                cs = [ledger.doc["containers"].get(k) for k in kids]
            if not 2 <= len(kids) <= int(os.environ.get("SIM_CAROUSEL_MAX", "10")) or any(
                    c is None or not c["item"] or c["account"] != account or _status_of(c) != "FINISHED" for c in cs):
                return _err(400, 100, 2207028)
            fetched = None
        else:
            if not url or (mt in ("REELS", "VIDEO") and "video_url" not in form):
                return _err(400, 100)
            fetched = _fetch_media(url, st.http_factory, int(os.environ.get("SIM_MAX_MEDIA_BYTES", str(300 << 20))),
                                   float(os.environ.get("SIM_FETCH_TIMEOUT", "60")))
            with ledger.lock:
                ledger.doc["counters"]["media_fetches"] += 1
                if not fetched["ok"]:
                    ledger.doc["counters"]["media_fetch_failures"] += 1
                ledger.log("media_fetch", account=account, **{k: v for k, v in fetched.items() if k != "ok"},
                           ok=fetched["ok"])
                ledger.save()
            if not fetched["ok"]:
                return _err(400, 9004, 2207052)          # media could not be fetched from the URI
        if fault == "malformed":
            return Response("{\"id\": ", media_type="application/json")
        kind = "VIDEO" if "video_url" in form else "IMAGE"
        with ledger.lock:
            cid = ledger.next_id()
            delay = float(fault.split(":", 1)[1]) if fault and fault.startswith("delay:") else _delay(
                "STORIES_VIDEO" if mt == "STORIES" and kind == "VIDEO" else mt if mt != "IMAGE" else kind)
            ledger.doc["containers"][cid] = {
                "account": account, "media_type": mt, "item": item, "kind": kind,
                "children": form.get("children", "").split(",") if mt == "CAROUSEL" else [],
                "caption_sha256": hashlib.sha256(form["caption"].encode()).hexdigest() if "caption" in form else None,
                "fetched": fetched, "created_at": _now(), "ready_at": _now() + delay,
                "expires_at": _now() + (0 if fault == "expire" else float(os.environ.get("SIM_CONTAINER_TTL", "86400"))),
                "status": "ERROR" if fault == "error_status" else "NEW", "publications": []}
            ledger.doc["counters"]["containers_created"] += 1
            ledger.save()
        body = json.dumps({"id": cid}).encode()
        if fault == "drop_response":
            return _dropping(body)
        return Response(body, media_type="application/json")

    @app.get(base + "/{object_id}/content_publishing_limit")
    def quota(object_id: str, request: Request):
        with ledger.lock:
            ledger.doc["counters"]["requests"]["quota"] += 1
            fault = ledger.fault("quota", object_id)
            ledger.log("quota", account=object_id, fault=fault)
            ledger.save()
        _grant, bad = auth(request)
        if bad:
            return bad
        if fault == "outage":
            return JSONResponse({"error": {"code": 2}}, status_code=503)
        if fault == "shape_changed":
            return {"data": [{"quota_usage": "lots", "limits": {"max": "?"}}]}
        cfg = _quota_cfg(object_id)
        return {"data": [{"quota_usage": _usage(object_id),
                          "config": {"quota_total": cfg["total"], "quota_duration": cfg["duration"]}}]}

    @app.get(base + "/{container_id}")
    def status(container_id: str, request: Request, fields: str = "status_code"):
        with ledger.lock:
            ledger.doc["counters"]["requests"]["status"] += 1
            fault = ledger.fault("status")
            ledger.log("status", container=container_id, fault=fault)
            ledger.save()
        grant, bad = auth(request)
        if bad:
            return bad
        if fault == "outage":
            return JSONResponse({"error": {"code": 2}}, status_code=503)
        if fault == "rate_limit":
            return _err(400, 4)
        if fault == "malformed":
            return Response("[1, 2", media_type="application/json")
        with ledger.lock:
            c = ledger.doc["containers"].get(container_id)
            if c is None or c["account"] not in _accounts_of(grant):
                return _err(400, 100, 2207006)
            if fault == "expire" and c["status"] != "PUBLISHED":
                c["expires_at"] = _now() - 1
                ledger.save()
            code = "WEIRD_NEW_STATE" if fault == "unknown_status" else _status_of(c)
            out = {"status_code": code, "id": container_id}
            if "sim_media_id" in fields.split(",") and code == "PUBLISHED" and fault != "hide_media_id" \
                    and os.environ.get("SIM_HIDE_MEDIA_ID", "false") != "true":
                out["sim_media_id"] = c["publications"][-1]
            return out

    @app.post(base + "/{account}/media_publish")
    async def publish(account: str, request: Request):
        form = await _form(request)
        cid = form.get("creation_id", "")
        with ledger.lock:
            ledger.doc["counters"]["requests"]["publish"] += 1
            fault = ledger.fault("publish", account)
            ledger.log("publish", account=account, container=cid, params=sorted(form), fault=fault)
            ledger.save()
        grant, bad = auth(request)
        if bad:
            return bad
        if fault == "outage":
            return JSONResponse({"error": {"code": 2}}, status_code=503)
        if fault == "rate_limit":
            return _err(400, 4)
        if fault == "revoked":
            return _err(401, 190)
        if fault == "reject":
            return _err(400, 9007, 2207027)
        with ledger.lock:
            c = ledger.doc["containers"].get(cid)
            if c is None or c["account"] != account or account not in _accounts_of(grant) or c["item"]:
                return _err(400, 100, 2207006)
            st_ = _status_of(c)
            if st_ in ("EXPIRED", "ERROR"):
                return _err(400, 24, 2207008)
            if st_ == "IN_PROGRESS":
                return _err(400, 9007, 2207027)
            if _usage(account) >= _quota_cfg(account)["total"]:
                return _err(400, 9, 2207042)
            ledger.doc["counters"]["publish_writes_accepted"] += 1
            media_id = ledger.next_id()
            c["status"] = "PUBLISHED"
            c["publications"].append(media_id)
            ledger.doc["publications"].append({"media_id": media_id, "container": cid, "account": account,
                                               "at": _now(), "media_type": c["media_type"]})
            ledger.doc["counters"]["publications_committed"] += 1
            ledger.save()                                  # durable BEFORE any byte of the response
        body = json.dumps({"id": media_id}).encode()
        if fault == "commit_then_drop":
            return _dropping(body)
        if fault == "commit_then_500":
            return JSONResponse({"error": {"code": 2}}, status_code=500)
        if fault == "commit_then_malformed":
            return Response(b"<html>gateway</html>", media_type="text/html")
        return Response(body, media_type="application/json")

    # --- admin (simulator only; never in production: the module refuses to import there) -------------
    if not admin_on:
        return

    @app.get("/sim/admin/publish/ledger")
    def ledger_view():
        with ledger.lock:
            d = ledger.doc
            return {"counters": d["counters"], "publications": d["publications"],
                    "containers": {k: {kk: vv for kk, vv in v.items()} for k, v in d["containers"].items()},
                    "log": d["log"][-2000:], "faults": d["faults"], "quota": d["quota"]}

    @app.post("/sim/admin/publish/faults")
    async def set_faults(request: Request):
        rules = (await request.json()).get("rules", [])
        with ledger.lock:
            ledger.doc["faults"] = [r for r in rules if isinstance(r, dict) and r.get("op") and r.get("mode")]
            ledger.save()
        return {"rules": len(ledger.doc["faults"])}

    @app.post("/sim/admin/publish/quota")
    async def set_quota(request: Request):
        body = await request.json()
        with ledger.lock:
            ledger.doc["quota"][str(body["account"])] = {k: int(body[k]) for k in ("total", "duration",
                                                                                     "external_usage") if k in body}
            ledger.save()
        return ledger.doc["quota"][str(body["account"])]

    @app.post("/sim/admin/publish/reset")
    def reset():
        ledger.reset()
        return {"reset": True}
