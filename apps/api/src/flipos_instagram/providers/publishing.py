"""Typed publish operations (Prompt 6): create a media container, read its status, publish it, read the
publishing quota. One Graph-shaped client implements them for two targets:

- the LOCAL simulator (``devtools/meta_sim``), which mirrors the provisional Facebook-Login-style shape
  (``POST /{ig_user_id}/media``, ``GET /{container_id}?fields=status_code``, ``POST /{ig_user_id}/media_publish``
  with ``creation_id``, ``GET /{ig_user_id}/content_publishing_limit``) under ``/sim-graph/<version>``;
- the LIVE contract (``graph.facebook.com/<version>``), built only when real publishing is fully configured and
  switched on (``Settings.live_publish_problems``). It is covered by mock-transport tests and stays UNVERIFIED
  against Meta until a company-authorized test post is observed.

Reference: Meta developer docs read on 2026-12-20 (IG User media / media_publish /
content_publishing_limit reference pages, IG Container reference, content-publishing guide; examples show
v27.0). Only the Facebook Login product is implemented; see docs/instagram/live-meta.md. Field names used here are the documented ones; anything the
simulator returns beyond them is a simulator-only test aid and is read only when the client was built
with ``simulator_extras=True``.

Safety: fixed allowlisted origin (scheme, host, port) and version; no redirects; no transport retries
(``retries=0``) and no retry wrapper for writes; bounded connect/read and an overall deadline; strict
response schemas; numeric-string ids only; the token travels in the Authorization header, never a URL;
nothing from a response body, header or URL is ever logged or stored except typed codes and ids.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import httpx

from .simulated import AllowlistTransport, EgressBlocked

_ID = re.compile(r"^[0-9]{1,30}$")
STATUS_CODES = ("IN_PROGRESS", "FINISHED", "ERROR", "EXPIRED", "PUBLISHED")
# Documented rate-limit codes (Graph rate-limiting page, 2026-12-20): app 4, user 17, page 32, custom 613,
# Instagram business-use-case 80002.
RATE_LIMIT_CODES = frozenset({4, 17, 32, 613, 80002})
AUTH_CODES = frozenset({190, 102})
MAX_BODY = 64 * 1024

Category = Literal["auth", "rate_limited", "rejected", "transient", "malformed", "config"]
SentState = Literal["not_sent", "maybe", "delivered"]


class PublishError(Exception):
    """``category`` is a typed class; ``code`` a sanitized identifier (``http_503``, ``graph_190``,
    ``timeout_read``...). ``sent`` says whether the provider may have received the request: ``not_sent``
    (connection never established / refused before sending), ``maybe`` (timeout or drop after the request
    left), ``delivered`` (the provider answered)."""

    def __init__(self, category: Category, code: str, sent: SentState, status: int | None = None) -> None:
        super().__init__(f"publish error: {category} {code}")
        self.category, self.code, self.sent, self.status = category, code[:48], sent, status

    @property
    def retryable_read(self) -> bool:
        return self.category in ("transient", "rate_limited")


class PublishDisabled(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class CreateSpec:
    """One container request. ``wire_kind`` maps FlipOS formats explicitly (see ``wire_params``)."""
    wire_kind: str                       # IMAGE | REELS | STORIES | CAROUSEL | CAROUSEL_IMAGE | CAROUSEL_VIDEO
    media_url: str | None = None         # fresh delivery URL (image_url / video_url)
    media_is_video: bool = False
    caption: str | None = None           # exact approved caption (parent / single only)
    children: tuple[str, ...] = ()       # carousel parent: ordered child container ids (namespaced)
    # Reels only, native Instagram audio: (audio_id, audio_volume 1-100, video_volume 1-100)
    audio: tuple[str, int, int] | None = None


@dataclass(frozen=True)
class ContainerState:
    status: str                          # one of STATUS_CODES or "UNKNOWN" (never opens a gate)
    media_id: str | None = None          # simulator extra only (id recovery); None for the real contract


@dataclass(frozen=True)
class MediaInfo:
    media_id: str
    permalink: str | None
    timestamp: datetime | None
    caption: str | None


@dataclass(frozen=True)
class AudioItem:
    """One entry of Instagram's audio library, exactly as reported (missing values stay None)."""
    audio_id: str
    title: str | None
    artist: str | None
    duration_ms: int | None
    audio_type: str
    artwork_url: str | None
    preview_url: str | None              # temporary; absent for some entries


@dataclass(frozen=True)
class Quota:
    usage: int
    total: int
    duration_s: int | None


def wire_params(spec: CreateSpec, children_raw: tuple[str, ...]) -> dict[str, str]:
    """Documented parameters only (IG User media reference + content-publishing guide):
    feed image: image_url, caption; Reel: media_type=REELS, video_url, caption; Story: media_type=STORIES and
    image_url or video_url (no caption: Stories show none; FlipOS refuses a non-empty Story caption before
    any request); carousel child: is_carousel_item=true plus image_url, or media_type=VIDEO + video_url;
    carousel parent: media_type=CAROUSEL, children (comma-separated ids, approved order), caption."""
    k = spec.wire_kind
    if k == "IMAGE":
        return _drop_none({"image_url": spec.media_url, "caption": spec.caption})
    if k == "REELS":
        audio = None
        if spec.audio is not None:
            audio_id, audio_volume, video_volume = spec.audio
            if not _ID.match(audio_id) or not (1 <= audio_volume <= 100 and 1 <= video_volume <= 100):
                raise PublishError("config", "invalid_audio_configuration", "not_sent")
            audio = json.dumps({"audio_id": audio_id, "audio_volume": audio_volume, "video_volume": video_volume},
                               separators=(",", ":"))
        return _drop_none({"media_type": "REELS", "video_url": spec.media_url, "caption": spec.caption,
                           "audio_configuration": audio})
    if k == "STORIES":
        return {"media_type": "STORIES", ("video_url" if spec.media_is_video else "image_url"): spec.media_url or ""}
    if k == "CAROUSEL_IMAGE":
        return {"is_carousel_item": "true", "image_url": spec.media_url or ""}
    if k == "CAROUSEL_VIDEO":
        return {"is_carousel_item": "true", "media_type": "VIDEO", "video_url": spec.media_url or ""}
    if k == "CAROUSEL":
        return _drop_none({"media_type": "CAROUSEL", "children": ",".join(children_raw), "caption": spec.caption})
    raise PublishError("config", "unsupported_wire_kind", "not_sent")


def _drop_none(d: dict) -> dict[str, str]:
    return {k: v for k, v in d.items() if v is not None}


class GraphPublishClient:
    def __init__(self, *, transport: httpx.BaseTransport, origin: str, path_prefix: str, version: str,
                 environment: str, namespace: str, connect_timeout: float, read_timeout: float,
                 total_deadline: float, simulator_extras: bool = False, app_secret: str | None = None) -> None:
        if not re.fullmatch(r"v\d{1,3}\.\d", version):
            raise PublishDisabled("invalid_version")
        self.environment, self.namespace, self.version = environment, namespace, version
        self.simulator_extras = simulator_extras
        self._app_secret = app_secret
        self._prefix = f"{path_prefix.rstrip('/')}/{version}"
        self._deadline = total_deadline
        self._http = httpx.Client(base_url=origin, transport=AllowlistTransport(transport, origin),
                                  follow_redirects=False, trust_env=False,
                                  timeout=httpx.Timeout(connect=connect_timeout, read=read_timeout,
                                                        write=read_timeout, pool=connect_timeout))

    def close(self) -> None:
        self._http.close()

    # --- ids ---------------------------------------------------------------------------------------
    def _raw(self, namespaced: str) -> str:
        if not isinstance(namespaced, str) or not namespaced.startswith(self.namespace):
            raise PublishError("config", "foreign_id_namespace", "not_sent")
        raw = namespaced[len(self.namespace):]
        if not _ID.match(raw):
            raise PublishError("config", "invalid_id", "not_sent")
        return raw

    def _ns(self, raw: object) -> str:
        if not isinstance(raw, str) or not _ID.match(raw):
            raise PublishError("malformed", "invalid_id_in_response", "delivered")
        return self.namespace + raw

    # --- transport ---------------------------------------------------------------------------------
    def _request(self, method: str, path: str, token: str, *, data: dict | None = None,
                 params: dict | None = None, max_body: int = MAX_BODY) -> dict:
        """Exactly one HTTP exchange. Never retried here; the caller's durable policy decides."""
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        if self._app_secret:        # live: proves the request comes from the app that owns the token
            proof = hmac.new(self._app_secret.encode(), token.encode(), hashlib.sha256).hexdigest()
            if method == "GET":
                params = {**(params or {}), "appsecret_proof": proof}
            else:
                data = {**(data or {}), "appsecret_proof": proof}
        started = time.monotonic()
        try:
            with self._http.stream(method, self._prefix + path, headers=headers, data=data, params=params) as r:
                chunks, size = [], 0
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > max_body:
                        raise PublishError("malformed", "response_too_large", "delivered", r.status_code)
                    if time.monotonic() - started > self._deadline:
                        raise PublishError("transient", "deadline_exceeded", "maybe", r.status_code)
                    chunks.append(chunk)
                status = r.status_code
                body = b"".join(chunks)
        except PublishError:
            raise
        except EgressBlocked:
            raise PublishError("config", "egress_blocked", "not_sent") from None
        except httpx.ConnectTimeout:
            raise PublishError("transient", "timeout_connect", "not_sent") from None
        except httpx.ConnectError:
            raise PublishError("transient", "connect_failed", "not_sent") from None
        except httpx.TimeoutException:
            raise PublishError("transient", "timeout_read", "maybe") from None
        except (httpx.TransportError, OSError):
            raise PublishError("transient", "connection_dropped", "maybe") from None
        if 300 <= status < 400:
            raise PublishError("malformed", "redirect_refused", "delivered", status)
        try:
            doc = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeDecodeError, ValueError):
            doc = None
        if status >= 500:
            raise PublishError("transient", f"http_{status}", "maybe", status)
        if status >= 400:
            raise self._graph_error(doc, status)
        if not isinstance(doc, dict):
            raise PublishError("malformed", "malformed_body", "delivered", status)
        return doc

    @staticmethod
    def _graph_error(doc: object, status: int) -> PublishError:
        err = doc.get("error") if isinstance(doc, dict) else None
        code = err.get("code") if isinstance(err, dict) else None
        sub = err.get("error_subcode") if isinstance(err, dict) else None
        if not isinstance(code, int) or isinstance(code, bool):
            return PublishError("rejected", f"http_{status}", "delivered", status)
        label = f"graph_{code}" + (f"_{sub}" if isinstance(sub, int) and not isinstance(sub, bool) else "")
        if code in AUTH_CODES or status == 401:
            return PublishError("auth", label, "delivered", status)
        if code in RATE_LIMIT_CODES:
            return PublishError("rate_limited", label, "delivered", status)
        return PublishError("rejected", label, "delivered", status)

    # --- operations --------------------------------------------------------------------------------
    def create_container(self, *, token: str, account_id: str, spec: CreateSpec) -> str:
        params = wire_params(spec, tuple(self._raw(c) for c in spec.children))
        doc = self._request("POST", f"/{self._raw(account_id)}/media", token, data=params)
        if set(doc) - {"id", "uri"}:
            raise PublishError("malformed", "unexpected_fields", "delivered")
        return self._ns(doc.get("id"))

    def container_status(self, *, token: str, container_id: str) -> ContainerState:
        fields = "status_code,id" + (",sim_media_id" if self.simulator_extras else "")
        doc = self._request("GET", f"/{self._raw(container_id)}", token, params={"fields": fields})
        if doc.get("id") is not None and self._ns(doc.get("id")) != container_id:
            raise PublishError("malformed", "container_id_mismatch", "delivered")
        code = doc.get("status_code")
        status = code if isinstance(code, str) and code in STATUS_CODES else "UNKNOWN"
        media = None
        if self.simulator_extras and status == "PUBLISHED" and doc.get("sim_media_id") is not None:
            media = self._ns(doc.get("sim_media_id"))
        return ContainerState(status=status, media_id=media)

    def publish(self, *, token: str, account_id: str, container_id: str) -> str:
        """The final, non-idempotent write. ``creation_id`` only; no idempotency header (none is
        documented), no retry of any kind."""
        doc = self._request("POST", f"/{self._raw(account_id)}/media_publish", token,
                            data={"creation_id": self._raw(container_id)})
        if set(doc) - {"id", "caption_add_on_attachment_status", "config_issue"}:
            raise PublishError("malformed", "unexpected_fields", "delivered")
        return self._ns(doc.get("id"))

    def quota(self, *, token: str, account_id: str) -> Quota:
        doc = self._request("GET", f"/{self._raw(account_id)}/content_publishing_limit", token,
                            params={"fields": "quota_usage,config"})
        data = doc.get("data")
        if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
            raise PublishError("malformed", "quota_shape_changed", "delivered")
        row = data[0]
        usage, cfg = row.get("quota_usage"), row.get("config")
        total = cfg.get("quota_total") if isinstance(cfg, dict) else None
        duration = cfg.get("quota_duration") if isinstance(cfg, dict) else None
        ints = all(isinstance(v, int) and not isinstance(v, bool) for v in (usage, total))
        if not ints or usage < 0 or total < 1 or (duration is not None and (not isinstance(duration, int)
                                                                           or isinstance(duration, bool)
                                                                           or duration <= 0)):
            raise PublishError("malformed", "quota_shape_changed", "delivered")
        return Quota(usage=usage, total=total, duration_s=duration)

    # --- live read-only helpers --------------------------------------------------------------------
    def _media(self, doc: object) -> MediaInfo:
        if not isinstance(doc, dict):
            raise PublishError("malformed", "malformed_media", "delivered")
        link, caption, when = doc.get("permalink"), doc.get("caption"), doc.get("timestamp")
        try:
            ts = datetime.strptime(when, "%Y-%m-%dT%H:%M:%S%z") if isinstance(when, str) else None
        except ValueError:
            ts = None
        ok = isinstance(link, str) and link.startswith("https://www.instagram.com/") and len(link) <= 500
        return MediaInfo(self._ns(doc.get("id")), link if ok else None, ts, caption if isinstance(caption, str) else None)

    def media_info(self, *, token: str, media_id: str) -> MediaInfo:
        """The published post itself. Its permalink is what an operator checks."""
        doc = self._request("GET", f"/{self._raw(media_id)}", token, params={"fields": "id,permalink,timestamp"})
        info = self._media(doc)
        if info.media_id != media_id:
            raise PublishError("malformed", "media_id_mismatch", "delivered")
        return info

    def recent_media(self, *, token: str, account_id: str, since: datetime, limit: int = 25) -> list[MediaInfo]:
        doc = self._request("GET", f"/{self._raw(account_id)}/media", token, max_body=512 * 1024, params={
            "fields": "id,permalink,timestamp,caption", "since": str(int(since.timestamp())), "limit": str(limit)})
        data = doc.get("data")
        if not isinstance(data, list):
            raise PublishError("malformed", "malformed_media_list", "delivered")
        return [self._media(d) for d in data]

    # --- Instagram's audio library (Facebook Login, USER token; Reels only) -------------------------
    @staticmethod
    def _audio(doc: object, fallback_type: str) -> AudioItem | None:
        if not isinstance(doc, dict):
            return None
        aid = doc.get("audio_id") or doc.get("id")
        if not isinstance(aid, str) or not _ID.match(aid):
            return None

        def s(k: str) -> str | None:
            v = doc.get(k)
            return v[:300] if isinstance(v, str) and v else None

        def link(*keys: str) -> str | None:
            for k in keys:
                v = doc.get(k)
                if isinstance(v, str) and v.startswith("https://") and len(v) <= 4000:
                    return v
            return None
        d = doc.get("duration_in_ms")
        return AudioItem(aid, s("title"), s("display_artist") or s("ig_username"),
                         d if isinstance(d, int) and not isinstance(d, bool) and d > 0 else None,
                         s("audio_type") or fallback_type,
                         link("cover_artwork_thumbnail_uri", "cover_artwork_thumbnail_url", "profile_picture_url"),
                         link("download_url"))

    def search_audio(self, *, token: str, account_id: str, audio_type: str, query: str | None) -> list[AudioItem]:
        """Without a query this is the documented trending list. Entries the API does not identify are dropped."""
        params = {"audio_type": audio_type, "user_id": self._raw(account_id)}
        if query:
            params["search_query"] = query
        doc = self._request("GET", "/ig_audio", token, params=params, max_body=2 * 1024 * 1024)
        rows = doc.get("audio")
        if not isinstance(rows, list):
            raise PublishError("malformed", "audio_shape_changed", "delivered")
        return [a for a in (self._audio(r, audio_type) for r in rows) if a is not None]

    def audio_info(self, *, token: str, account_id: str, audio_id: str) -> AudioItem:
        if not _ID.match(audio_id):
            raise PublishError("config", "invalid_audio_id", "not_sent")
        doc = self._request("GET", f"/{audio_id}", token, params={"user_id": self._raw(account_id)})
        item = self._audio(doc, "music")
        if item is None or item.audio_id != audio_id:
            raise PublishError("malformed", "audio_shape_changed", "delivered")
        return item


# ------------------------------------------------------------------------------------------- factories
_override: GraphPublishClient | None = None
_cached: GraphPublishClient | None = None


def set_client_override(client: GraphPublishClient | None) -> None:
    """Tests and the simulator-backed harness only."""
    global _override, _cached
    _override, _cached = client, None


def get_client() -> GraphPublishClient:
    """The ONLY way the dispatcher gets a publish client. Refuses unless publishing to this process's one target
    (the simulator, or Instagram) is fully configured and switched on; never mixes the two."""
    from ..settings import get_settings
    global _cached
    s = get_settings()
    problem = s.publish_config_problem()
    if problem:
        raise PublishDisabled(problem)
    if _override is not None:
        if _override.environment != s.publish_target:
            raise PublishDisabled("client_environment_mismatch")
        return _override
    if _cached is None or _cached.environment != s.publish_target:
        _cached = live_client(s) if s.publish_target == "live" else simulated_client(s.sim_internal_url, s)
    return _cached


def get_audio_client() -> GraphPublishClient:
    """Read-only access to Instagram's audio library for the composer. Needs the live provider and the explicit
    capability flag; it does not need (or allow) publishing."""
    from ..settings import get_settings
    s = get_settings()
    if s.instagram_provider_mode != "live" or not s.instagram_native_audio_enabled or s.meta_problems():
        raise PublishDisabled("native_audio_disabled")
    if _override is not None and _override.environment == "live":
        return _override
    return live_client(s)


def simulated_client(origin: str, s, transport: httpx.BaseTransport | None = None) -> GraphPublishClient:
    return GraphPublishClient(
        transport=transport or httpx.HTTPTransport(retries=0), origin=origin, path_prefix="/sim-graph",
        version=s.publish_graph_version, environment="simulated", namespace="sim:",
        connect_timeout=s.publish_http_connect_timeout, read_timeout=s.publish_http_read_timeout,
        total_deadline=s.publish_http_total_deadline, simulator_extras=True)


LIVE_ORIGIN = "https://graph.facebook.com"   # the Facebook Login host; Instagram Login uses another one


def live_client(s, transport: httpx.BaseTransport | None = None) -> GraphPublishClient:
    """The real contract. Unlike ``get_client`` this does not check that publishing is on: callers go through
    ``get_client`` / ``get_audio_client``."""
    secret = s.meta_app_secret.get_secret_value().strip() if s.meta_app_secret else ""
    if not secret:
        raise PublishDisabled("live_config_incomplete")
    return GraphPublishClient(
        transport=transport or httpx.HTTPTransport(retries=0), origin=LIVE_ORIGIN, path_prefix="",
        version=s.publish_graph_version, environment="live", namespace="", app_secret=secret,
        connect_timeout=s.publish_http_connect_timeout, read_timeout=s.publish_http_read_timeout,
        total_deadline=s.publish_http_total_deadline)


def provisional_live_client(transport: httpx.MockTransport, *, version: str = "v27.0") -> GraphPublishClient:
    """The live request shape for contract tests ONLY: it accepts nothing but an ``httpx.MockTransport`` (no
    socket can be opened)."""
    if not isinstance(transport, httpx.MockTransport):
        raise PublishDisabled("live_contract_requires_mock_transport")
    return GraphPublishClient(transport=transport, origin=LIVE_ORIGIN, path_prefix="", version=version,
                              environment="live", namespace="", connect_timeout=2.0, read_timeout=10.0,
                              total_deadline=20.0, simulator_extras=False)
