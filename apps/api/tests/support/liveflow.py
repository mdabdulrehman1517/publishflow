"""LIVE code paths with no network: a strict in-memory stand-in for graph.facebook.com and for an R2 bucket.

These are MOCKS built from the public documentation. A green test here shows that this application sends the
documented requests and reacts safely to the answers; it is not evidence that Meta or Cloudflare behave this way.
Test support only; never imported by production code.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, parse_qsl, urlsplit

import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import ClientError
from pydantic import SecretStr

from flipos_instagram.dispatch import publisher
from flipos_instagram.media import clock as mclock
from flipos_instagram.media import storage as st
from flipos_instagram.providers import publishing as pub
from flipos_instagram.providers import registry
from flipos_instagram.providers.facebook import FacebookLoginAdapter, http_client
from flipos_instagram.settings import LIVE_AUTHORIZATION_PHRASE, get_settings
from tests.support import dispatchflow as dfw
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf
from tests.support import simflow

APP_ID, APP_SECRET = "1234567890", "synthetic-meta-app-secret-0001"
ACCOUNT, OTHER_ACCOUNT = "17841400000000001", "17841400000000002"
R2_ACCOUNT, BUCKET = "0123456789abcdef0123456789abcdef", "publishflow-test"
SCOPES = ["instagram_basic", "instagram_content_publish", "pages_show_list", "pages_read_engagement"]


# --------------------------------------------------------------------------------------------- R2
class _Body(io.BytesIO):
    def iter_chunks(self, size: int):
        while chunk := self.read(size):
            yield chunk


class FakeBucket:
    """The boto3 calls R2Storage makes, plus the HTTP side of signed links. Links are signed by the real SDK, and the
    HTTP side answers only a link this bucket signed, before it expires, with the signed method, type and size."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.signed: dict[str, tuple[str, dict, datetime]] = {}
        self.cors = None
        self._sdk = boto3.client("s3", endpoint_url=f"https://{R2_ACCOUNT}.r2.cloudflarestorage.com", region_name="auto",
                                 aws_access_key_id="AKIDTEST", aws_secret_access_key="synthetic-r2-secret",
                                 config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                                               request_checksum_calculation="when_required"))

    def _get(self, key, op):
        if key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}, "ResponseMetadata": {"HTTPStatusCode": 404}}, op)
        return self.objects[key]

    def generate_presigned_url(self, op, *, HttpMethod, ExpiresIn, Params):
        url = self._sdk.generate_presigned_url(op, HttpMethod=HttpMethod, ExpiresIn=ExpiresIn, Params=Params)
        self.signed[url] = (HttpMethod, Params, mclock.now() + timedelta(seconds=ExpiresIn))
        return url

    def head_object(self, *, Bucket, Key):
        data, ctype = self._get(Key, "HeadObject")
        return {"ContentLength": len(data), "ContentType": ctype}

    def get_object(self, *, Bucket, Key, Range=None):
        data, _ = self._get(Key, "GetObject")
        if Range:
            a, b = Range.removeprefix("bytes=").split("-")
            data = data[int(a):int(b) + 1]
        return {"Body": _Body(data)}

    def put_object(self, *, Bucket, Key, Body, ContentType):
        self.objects[Key] = (Body.read(), ContentType)

    def copy_object(self, *, Bucket, Key, CopySource):
        self.objects[Key] = self._get(CopySource["Key"], "CopyObject")

    def delete_object(self, *, Bucket, Key):
        self.objects.pop(Key, None)

    def list_objects_v2(self, *, Bucket, Prefix, ContinuationToken=None):
        return {"Contents": [{"Key": k, "Size": len(v[0]), "LastModified": datetime.now(UTC)}
                             for k, v in self.objects.items() if k.startswith(Prefix)], "IsTruncated": False}

    def put_bucket_cors(self, *, Bucket, CORSConfiguration):
        self.cors = CORSConfiguration

    def handle(self, request: httpx.Request) -> httpx.Response:
        got = self.signed.get(str(request.url))
        if got is None or got[0] != request.method or mclock.now() >= got[2]:
            return httpx.Response(403, headers={"content-type": "application/xml"}, content=b"<Error/>")
        key = got[1]["Key"]
        if request.method == "PUT":
            body = request.read()
            if request.headers.get("content-type") != got[1]["ContentType"] or len(body) != got[1]["ContentLength"]:
                return httpx.Response(403, content=b"<Error/>")
            self.objects[key] = (body, got[1]["ContentType"])
            return httpx.Response(200)
        if key not in self.objects:
            return httpx.Response(404)
        data, ctype = self.objects[key]
        rng = request.headers.get("range")
        if not rng:
            return httpx.Response(200, content=data, headers={"content-type": ctype})
        a, b = rng.removeprefix("bytes=").split("-")
        return httpx.Response(206, content=data[int(a):int(b) + 1], headers={"content-type": ctype})

    def http(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))


# --------------------------------------------------------------------------------------------- Meta
OPS = {("GET", "access_token"): "token", ("GET", "debug_token"): "debug_token", ("GET", "accounts"): "accounts", ("GET", "me"): "me",
       ("POST", "media"): "create", ("GET", "media"): "recent", ("POST", "media_publish"): "publish",
       ("GET", "content_publishing_limit"): "quota", ("GET", "ig_audio"): "audio_search"}


@dataclass
class FakeMeta:
    """Only documented requests are answered; anything else is recorded in ``unexpected`` and fails the test."""
    scopes: list[str] = field(default_factory=lambda: list(SCOPES))
    app_id: str = APP_ID
    valid: bool = True
    now: object = None                                  # () -> datetime, for media timestamps
    fault: dict = field(default_factory=dict)           # one-shot: op -> timeout_before|timeout_after|status:N|graph:N
    log: list[tuple[str, dict]] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)
    containers: dict[str, dict] = field(default_factory=dict)
    media: list[dict] = field(default_factory=list)
    quota_usage: int = 0
    quota_total: int = 100
    audio_gone: bool = False
    codes: set = field(default_factory=set)
    user_id: str = "990001"
    user_name: str = "Dana Example"
    seq: int = 0

    def count(self, op: str) -> int:
        return len(self.calls(op))

    def calls(self, op: str) -> list[dict]:
        return [p for o, p in self.log if o == op]

    def _id(self) -> str:
        self.seq += 1
        return f"1790000000000{self.seq:04d}"

    def code(self) -> str:
        c = uuid.uuid4().hex
        self.codes.add(c)
        return c

    def _error(self, code: int, status: int = 400) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "secret detail", "code": code}})

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "graph.facebook.com" and request.url.scheme == "https", request.url.host
        p = dict(parse_qsl(request.content.decode())) if request.method == "POST" else dict(request.url.params)
        assert request.url.path.startswith("/v27.0/"), request.url.path
        path = request.url.path[6:]
        op = self._op(request.method, path)
        self.log.append((op, p))
        auth = request.headers.get("authorization", "").removeprefix("Bearer ")
        if op in ("token", "debug_token"):
            assert not auth
        else:
            want = hmac.new(APP_SECRET.encode(), auth.encode(), hashlib.sha256).hexdigest()
            if not auth or p.get("appsecret_proof") != want:
                return self._error(100)
        f = self.fault.pop(op, "")
        if f == "timeout_before":
            raise httpx.ReadTimeout("t")
        if f.startswith("graph:"):
            return self._error(int(f[6:]))
        r = self._run(op, path, p, auth)
        if f == "timeout_after":
            raise httpx.ReadTimeout("t")
        return httpx.Response(int(f[7:])) if f.startswith("status:") else r

    def _op(self, method: str, path: str) -> str:
        last = path.rsplit("/", 1)[-1]
        if (method, last) in OPS:
            return OPS[(method, last)]
        if method == "GET" and last in self.containers:
            return "status"
        if method == "GET" and any(m["id"] == last for m in self.media):
            return "media"
        if method == "GET" and last.startswith("555"):
            return "audio"
        if method == "GET" and last in (ACCOUNT, OTHER_ACCOUNT):
            return "account"
        self.unexpected.append(f"{method} {path}")
        return "unexpected"

    def _run(self, op: str, path: str, p: dict, auth: str) -> httpx.Response:
        body = getattr(self, f"_do_{op}", lambda *_: None)(path[1:], p, auth)
        return body if isinstance(body, httpx.Response) else (
            self._error(100) if body is None else httpx.Response(200, json=body))

    def _do_token(self, _id, p, _auth):
        if p["client_id"] != APP_ID or p["client_secret"] != APP_SECRET:
            return self._error(101)
        if p.get("grant_type") == "client_credentials":
            return {"access_token": f"{APP_ID}|app", "token_type": "bearer"}
        if p.get("grant_type") == "fb_exchange_token":
            return {"access_token": "EAAlonglived", "expires_in": 5184000} if p["fb_exchange_token"] == "EAAshort" else None
        if p.get("code") not in self.codes:
            return None
        self.codes.discard(p["code"])
        return {"access_token": "EAAshort"}

    def _do_debug_token(self, _id, p, _auth):
        page = p["input_token"].startswith("EAApage")
        return {"data": {"app_id": self.app_id, "is_valid": self.valid, "scopes": self.scopes, "user_id": self.user_id,
                         "expires_at": 0 if page else 1_900_000_000}}

    def _do_me(self, *_):
        return {"id": self.user_id, "name": self.user_name}

    def _do_accounts(self, *_):
        return {"data": [
            {"id": "880001", "name": "Acme Page", "access_token": "EAApage1", "tasks": ["CREATE_CONTENT", "MANAGE"],
             "instagram_business_account": {"id": ACCOUNT, "username": "acme_live"}},
            {"id": "880002", "name": "Read-only Page", "access_token": "EAApage2", "tasks": ["ANALYZE"],
             "instagram_business_account": {"id": OTHER_ACCOUNT, "username": "other_live"}},
            {"id": "880003", "name": "No Instagram", "access_token": "EAApage3", "tasks": ["MANAGE"]}],
            "paging": {"cursors": {"after": "x"}}}

    def _do_account(self, i, *_):
        return {"id": i, "username": "acme_live"}

    def _do_create(self, _i, p, auth):
        assert auth == "EAApage1"
        cid = self._id()
        self.containers[cid] = {"params": p, "status": "FINISHED"}
        return {"id": cid}

    def _do_status(self, i, *_):
        return {"id": i, "status_code": self.containers[i]["status"]}

    def _do_quota(self, *_):
        return {"data": [{"quota_usage": self.quota_usage,
                          "config": {"quota_total": self.quota_total, "quota_duration": 86400}}]}

    def _do_publish(self, _i, p, _auth):
        c = self.containers[p["creation_id"]]
        c["status"], mid = "PUBLISHED", self._id()
        when = self.now() if self.now else datetime.now(UTC)
        self.media.insert(0, {"id": mid, "permalink": f"https://www.instagram.com/p/T{mid[-4:]}/",
                              "timestamp": when.strftime("%Y-%m-%dT%H:%M:%S+0000"),
                              "caption": c["params"].get("caption", "")})
        return {"id": mid}

    def _do_recent(self, *_):
        return {"data": self.media}

    def _do_media(self, i, *_):
        return {k: v for k, v in next(m for m in self.media if m["id"] == i).items() if k != "caption"}

    def _do_audio_search(self, _i, _p, auth):
        assert auth == "EAAlonglived", "Instagram's audio library needs the user token"
        return {"audio": [{"audio_id": "5550001", "title": "Synthetic Song", "display_artist": "Test Artist",
                           "duration_in_ms": 30000, "audio_type": "music", "download_url": "https://example.test/preview"},
                          {"title": "no id: dropped"}]}

    def _do_audio(self, i, _p, auth):
        assert auth == "EAAlonglived"
        return None if self.audio_gone else {"audio_id": i, "title": "Synthetic Song"}


# --------------------------------------------------------------------------------------------- wiring
@dataclass
class Live:
    meta: FakeMeta
    bucket: FakeBucket
    adapter: FacebookLoginAdapter
    rig: dfw.Rig | None = None
    trace: list = field(default_factory=list)

    def tick(self, rounds: int = 1, step: int = 0) -> None:
        for _ in range(rounds):
            self.rig.sweep()
            self.rig.relay()
            self.trace += self.rig.deliver()
            if step:
                self.rig.advance(seconds=step)

    def until(self, db, pid, statuses: set[str], *, rounds: int = 25) -> str:
        for _ in range(rounds):
            if dfw.post(db, pid).status in statuses:
                break
            self.tick()
        p = dfw.post(db, pid)
        assert p.status in statuses, (p.status, p.publish_stage, p.publish_reason, p.dispatch_reason, self.trace[-8:])
        return p.status


def enable(monkeypatch, *, publishing: bool = True, at: datetime = dfw.T0, **settings) -> Live:
    s = get_settings()
    values = {"instagram_provider_mode": "live", "meta_app_id": APP_ID, "meta_app_secret": SecretStr(APP_SECRET),
              "storage_backend": "r2", "r2_account_id": R2_ACCOUNT, "r2_bucket": BUCKET, "r2_access_key_id": "AKIDTEST",
              "r2_secret_access_key": SecretStr("synthetic-r2-secret"), "live_approved_account_ids_raw": ACCOUNT,
              "live_publishing_authorization": LIVE_AUTHORIZATION_PHRASE, "publish_poll_interval_seconds": 5,
              "publish_reconcile_interval_seconds": 30, "publish_quota_defer_seconds": 30, **settings}
    for k, v in values.items():
        monkeypatch.setattr(s, k, v)
    bucket, meta = FakeBucket(), FakeMeta()
    st.set_storage_override(st.R2Storage(account_id=R2_ACCOUNT, access_key_id="x", secret_access_key="x", bucket=BUCKET,
                                         client=bucket))
    transport = httpx.MockTransport(meta.handle)
    adapter = FacebookLoginAdapter(http=http_client(timeout=3, transport=transport), app_id=APP_ID,
                                   app_secret=APP_SECRET, version="v27.0", stories_enabled=s.instagram_stories_enabled)
    registry.set_adapter_override(adapter)
    publisher.set_delivery_http(bucket.http)
    pub.set_client_override(pub.live_client(s, transport=transport))
    live = Live(meta, bucket, adapter)
    if publishing:
        monkeypatch.setattr(s, "dispatch_enabled", True)
        monkeypatch.setattr(s, "live_publishing_enabled", True)
        live.rig = dfw.enable(monkeypatch, at)
        meta.now = lambda: live.rig.clock.at
        assert s.publish_config_problem() is None, s.publish_config_problem()
    return live


def disable() -> None:
    registry.set_adapter_override(None)
    publisher.set_delivery_http(None)
    pub.set_client_override(None)
    st.set_storage_override(None)


def callback_url(live: Live, authorize_url: str, *, code: str | None = None, state: str | None = None) -> str:
    u = urlsplit(authorize_url)
    assert (u.scheme, u.hostname, u.path) == ("https", "www.facebook.com", "/v27.0/dialog/oauth")
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    assert q["redirect_uri"] == "http://localhost:3000/api/instagram/callback" and q["client_id"] == APP_ID
    assert q["response_type"] == "code" and set(q["scope"].split(",")) == set(SCOPES)
    return f"{q['redirect_uri']}?state={state or q['state']}&code={code or live.meta.code()}"


def to_selection(sess, live: Live, cid) -> dict:
    r = simflow.callback(sess, callback_url(live, simflow.start(sess, cid)["authorize_url"]))
    assert r.status_code == 303 and r.headers["location"] == "/settings/instagram?result=choose", r.headers
    return simflow.status(sess, cid)


def connect(world, session_for, live: Live, *, who: str = "alice", client: str = "a"):
    s = session_for(world.email(who), world.password)
    cid = str(world.clients[client].id)
    r = simflow.select(s, cid, to_selection(s, live, cid), "acme_live")
    assert r.status_code == 200, r.text
    conn = r.json()["connection"]
    return s, cid, {"connection_id": conn["id"], "connection_generation": conn["generation"]}


def upload(live: Live, s, cid, data: bytes, content_type: str, purpose: str, filename: str = "file") -> dict:
    """The browser's path to R2: signed PUT straight to the bucket, then complete, then the media worker."""
    r = mf.start(s, cid, size=len(data), content_type=content_type, purpose=purpose, filename=filename)
    assert r.status_code == 201, r.text
    put = r.json()["put"]
    with live.bucket.http() as http:
        got = http.put(put["url"], content=data, headers=put["headers"])
    assert got.status_code == 200, got.status_code
    c = mf.complete(s, cid, r.json()["upload_id"])
    assert c.status_code == 200, c.text
    mf.drain()
    return mf.status(s, cid, r.json()["upload_id"]).json()


def destination(world, session_for, live: Live) -> dfw.Dest:
    s, cid, dest = connect(world, session_for, live)
    up = upload(live, s, cid, fx.jpeg(1080, 1080), "image/jpeg", "FEED_IMAGE")
    assert up["status"] == "READY", up
    return dfw.Dest(s, cid, dest, up["asset"]["id"])
