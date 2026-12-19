"""HMAC capabilities for the LOCAL storage adapter (the equivalent of an R2 presigned URL).

A capability is a narrow, expiring permission for one method on one object, separate from session
cookies. It cannot read, approve or attach anything. The key (MEDIA_SIGNING_KEY) is separate from
SESSION_SECRET; when it is missing, uploads fail closed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac

from ..settings import get_settings


class SigningKeyMissing(Exception):
    pass


def _key() -> bytes:
    raw = get_settings().media_signing_key
    value = raw.get_secret_value().strip() if raw else ""
    if len(value) < 32:
        raise SigningKeyMissing("MEDIA_SIGNING_KEY is not configured")
    return value.encode()


def sign(*parts: str | int) -> str:
    msg = "\n".join(str(p) for p in parts).encode()
    digest = hmac.new(_key(), msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def verify(signature: str | None, *parts: str | int) -> bool:
    if not signature or len(signature) > 100:
        return False
    try:
        expected = sign(*parts)
    except SigningKeyMissing:
        return False
    return hmac.compare_digest(expected, signature)
