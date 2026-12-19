"""Internal delivery contract for future publishing (Prompt 3 defines it; no scheduler uses it yet).

    issue(asset)          -> fresh, time-limited GET access, generated at PREPARATION time.
    check(grant, fetcher) -> does the URL actually serve the verified bytes, right now?

Revisions never store URLs: a post scheduled today for next month gets a NEW grant when it is prepared
next month (T3-05). ``check`` is what a preparation step must call before handing a URL to a provider;
any failure stops before publishing with an actionable code (T3-06). Only a fake fetcher and the local
signed endpoint are exercised here. Real provider fetch compatibility is UNVERIFIED.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import UploadAsset
from ..settings import get_settings
from . import clock
from . import storage as st

RANGE_PROBE_BYTES = 1024


@dataclass(frozen=True)
class DeliveryGrant:
    asset_id: uuid.UUID
    url: str
    method: str
    issued_at: datetime
    expires_at: datetime
    content_type: str
    byte_size: int
    sha256: str


@dataclass
class FetchResponse:
    status: int
    headers: dict[str, str]
    body: bytes = b""


class Fetcher(Protocol):
    def __call__(self, url: str, headers: dict[str, str]) -> FetchResponse: ...


class DeliveryError(Exception):
    def __init__(self, code: str, message: str, remedy: str) -> None:
        super().__init__(code)
        self.code, self.message, self.remedy = code, message, remedy


FAILURES = {
    "asset_unavailable": ("The media is not available for delivery (missing or purged).",
                          "Attach the media again before preparing the post."),
    "delivery_expired": ("The delivery link expired before it was used.",
                         "Prepare the post again; a fresh link is generated at preparation time."),
    "delivery_access_denied": ("The storage refused access to the media.",
                               "Check the storage configuration, then prepare again."),
    "delivery_not_found": ("The storage reported that the media is missing.",
                           "Re-upload the media and attach it again."),
    "delivery_html_response": ("The media URL returned a web page instead of the media.",
                               "Check that the URL points at private storage, not a login or error page."),
    "delivery_redirect_unapproved": ("The media URL redirected to an unapproved location.",
                                     "Serve media only from the configured storage host."),
    "delivery_wrong_type": ("The media URL returned a different content type than the verified asset.",
                            "Check the storage object's metadata, then prepare again."),
    "delivery_bytes_mismatch": ("The media URL returned different bytes than the verified asset.",
                                "Do not publish. Re-upload the media."),
    "delivery_range_unsupported": ("The media URL does not support byte ranges.",
                                   "Serve the media from storage that honours Range requests."),
    "delivery_unreachable": ("The media URL could not be reached.", "Retry preparation later."),
}


def _fail(code: str) -> DeliveryError:
    msg, remedy = FAILURES[code]
    return DeliveryError(code, msg, remedy)


def issue(db: Session, storage: st.Storage, *, client_id: uuid.UUID, asset_id: uuid.UUID,
          ttl_seconds: int | None = None) -> DeliveryGrant:
    a = db.execute(select(UploadAsset).where(UploadAsset.id == asset_id, UploadAsset.client_id == client_id)
                   ).scalar_one_or_none()
    if a is None or a.status != "READY":
        raise _fail("asset_unavailable")
    now = clock.now()
    exp = now + timedelta(seconds=ttl_seconds or get_settings().media_delivery_ttl_seconds)
    url = storage.presign_get(asset_id=a.id, key=a.storage_key, content_type=a.content_type, expires_at=exp)
    return DeliveryGrant(asset_id=a.id, url=url, method="GET", issued_at=now, expires_at=exp,
                         content_type=a.content_type, byte_size=a.byte_size, sha256=a.sha256)


def check(grant: DeliveryGrant, fetch: Fetcher, *, approved_hosts: Iterable[str]) -> None:
    """Raise DeliveryError unless the grant is fresh and serves exactly the verified bytes, with the right
    type, and supports byte ranges."""
    if clock.now() >= grant.expires_at:
        raise _fail("delivery_expired")
    approved = {h.lower() for h in approved_hosts}
    if (urlsplit(grant.url).hostname or "").lower() not in approved:
        raise _fail("delivery_redirect_unapproved")
    try:
        full = fetch(grant.url, {})
    except OSError:
        raise _fail("delivery_unreachable") from None
    _check_status(full, approved)
    ctype = (full.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype.startswith("text/html") or full.body[:15].lstrip().lower().startswith((b"<!doctype", b"<html")):
        raise _fail("delivery_html_response")
    if ctype != grant.content_type:
        raise _fail("delivery_wrong_type")
    if len(full.body) != grant.byte_size or hashlib.sha256(full.body).hexdigest() != grant.sha256:
        raise _fail("delivery_bytes_mismatch")
    end = min(grant.byte_size, RANGE_PROBE_BYTES) - 1
    part = fetch(grant.url, {"Range": f"bytes=0-{end}"})
    _check_status(part, approved, partial=True)
    if part.status != 206 or part.body != full.body[: end + 1]:
        raise _fail("delivery_range_unsupported")


def _check_status(r: FetchResponse, approved: set[str], partial: bool = False) -> None:
    if 300 <= r.status < 400:
        target = (urlsplit(r.headers.get("location") or "").hostname or "").lower()
        raise _fail("delivery_redirect_unapproved" if target not in approved else "delivery_unreachable")
    if r.status in (401, 403):
        raise _fail("delivery_expired" if "expired" in (r.headers.get("x-flipos-reason") or "") else
                    "delivery_access_denied")
    if r.status == 404:
        raise _fail("delivery_not_found")
    if r.status not in ((200, 206) if partial else (200,)):
        raise _fail("delivery_unreachable")
