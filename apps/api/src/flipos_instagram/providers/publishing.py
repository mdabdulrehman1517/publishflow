"""Typed publish operations (Prompt 6): create a media container, read its status, publish it, read the
publishing quota. One Graph-shaped client implements them for two targets:

- the LOCAL simulator (``devtools/meta_sim``), which mirrors the provisional Facebook-Login-style shape
  (``POST /{ig_user_id}/media``, ``GET /{container_id}?fields=status_code``, ``POST /{ig_user_id}/media_publish``
  with ``creation_id``, ``GET /{ig_user_id}/content_publishing_limit``) under ``/sim-graph/<version>``;
- the PROVISIONAL real contract (``graph.facebook.com/<version>``), which in this phase can only be built
  around an injected ``httpx.MockTransport``: no flag combination constructs it with a network transport.

Reference: Meta developer docs read on 2026-12-20 (IG User media / media_publish /
content_publishing_limit reference pages, IG Container reference, content-publishing guide; examples show
v27.0). The login product (Facebook Login vs Instagram Login) and Graph version are NOT confirmed by the
company; see docs/instagram/decisions.md. Field names used here are the documented ones; anything the
simulator returns beyond them is a simulator-only test aid and is read only when the client was built
with ``simulator_extras=True``.

Safety: fixed allowlisted origin (scheme, host, port) and version; no redirects; no transport retries
(``retries=0``) and no retry wrapper for writes; bounded connect/read and an overall deadline; strict
response schemas; numeric-string ids only; the token travels in the Authorization header, never a URL;
nothing from a response body, header or URL is ever logged or stored except typed codes and ids.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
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


@dataclass(frozen=True)
class ContainerState:
    status: str                          # one of STATUS_CODES or "UNKNOWN" (never opens a gate)
    media_id: str | None = None          # simulator extra only (id recovery); None for the real contract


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
        return _drop_none({"media_type": "REELS", "video_url": spec.media_url, "caption": spec.caption})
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
                 total_deadline: float, simulator_extras: bool = False) -> None:
        if not re.fullmatch(r"v\d{1,3}\.\d", version):
            raise PublishDisabled("invalid_version")
        self.environment, self.namespace, self.version = environment, namespace, version
        self.simulator_extras = simulator_extras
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
                 params: dict | None = None) -> dict:
        """Exactly one HTTP exchange. Never retried here; the caller's durable policy decides."""
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        started = time.monotonic()
        try:
            with self._http.stream(method, self._prefix + path, headers=headers, data=data, params=params) as r:
                chunks, size = [], 0
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > MAX_BODY:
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


# ------------------------------------------------------------------------------------------- factories
_override: GraphPublishClient | None = None
_cached: GraphPublishClient | None = None


def set_client_override(client: GraphPublishClient | None) -> None:
    """Tests and the simulator-backed harness only."""
    global _override, _cached
    _override, _cached = client, None


def get_client() -> GraphPublishClient:
    """The ONLY way runtime code gets a publish client. Refuses unless simulated publishing is fully
    configured; never returns a client that can reach anything but the configured simulator."""
    from ..settings import get_settings
    global _cached
    s = get_settings()
    problem = s.publish_config_problem()
    if problem:
        raise PublishDisabled(problem)
    if _override is not None:
        return _override
    if _cached is None:
        _cached = simulated_client(s.sim_internal_url, s)
    return _cached


def simulated_client(origin: str, s, transport: httpx.BaseTransport | None = None) -> GraphPublishClient:
    return GraphPublishClient(
        transport=transport or httpx.HTTPTransport(retries=0), origin=origin, path_prefix="/sim-graph",
        version=s.publish_graph_version, environment="simulated", namespace="sim:",
        connect_timeout=s.publish_http_connect_timeout, read_timeout=s.publish_http_read_timeout,
        total_deadline=s.publish_http_total_deadline, simulator_extras=True)


LIVE_ORIGIN = "https://graph.facebook.com"   # Facebook-Login-style host (provisional, unconfirmed)


def provisional_live_client(transport: httpx.MockTransport, *, version: str = "v27.0") -> GraphPublishClient:
    """The real-shaped contract, for contract tests ONLY: it accepts nothing but an ``httpx.MockTransport``
    (no socket can be opened), and live mode is refused at startup anyway. Real Meta compatibility is
    UNVERIFIED until a separate, company-authorized staging test."""
    if not isinstance(transport, httpx.MockTransport):
        raise PublishDisabled("live_contract_requires_mock_transport")
    return GraphPublishClient(transport=transport, origin=LIVE_ORIGIN, path_prefix="", version=version,
                              environment="live", namespace="", connect_timeout=2.0, read_timeout=10.0,
                              total_deadline=20.0, simulator_extras=False)
