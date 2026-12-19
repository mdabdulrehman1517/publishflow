"""Authenticated encryption for provider tokens and other short-lived connection secrets.

- Algorithm: AES-256-GCM (``cryptography``), 96-bit random nonce per value.
- Keys: ``TOKEN_ENCRYPTION_KEYS="k2:<base64url 32 bytes>,k1:<...>"`` plus ``TOKEN_ENCRYPTION_ACTIVE_KEY``.
  New values use the active key; any listed key can decrypt, so rotation never makes old rows
  unreadable. Keys live outside the database and are never the session secret.
- Envelope stored in the DB: ``v1.<key_id>.<nonce b64url>.<ciphertext b64url>``.
- AAD binds a ciphertext to its row and purpose, so a value copied into another row or tenant fails
  authentication instead of decrypting.
- Any problem with the key configuration raises ``TokenKeyUnavailable``. Callers fail closed (HTTP 503)
  and never write, replace or "repair" stored records.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..settings import get_settings

_KEY_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_VERSION = "v1"


class TokenKeyUnavailable(Exception):
    """The key ring is missing, malformed, or lacks the key a stored value needs."""


class TokenDecryptError(Exception):
    """A stored value failed authentication (wrong row/purpose, or tampered)."""


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


@dataclass(frozen=True)
class KeyRing:
    keys: dict[str, bytes]
    active: str

    def encrypt(self, plaintext: str, aad: str) -> str:
        nonce = os.urandom(12)
        ct = AESGCM(self.keys[self.active]).encrypt(nonce, plaintext.encode(), aad.encode())
        return f"{_VERSION}.{self.active}.{_b64e(nonce)}.{_b64e(ct)}"

    def decrypt(self, envelope: str, aad: str) -> str:
        version, key_id, nonce, ct = _split(envelope)
        if version != _VERSION:
            raise TokenDecryptError("unsupported envelope version")
        key = self.keys.get(key_id)
        if key is None:
            raise TokenKeyUnavailable(f"stored value needs key '{key_id}', which is not configured")
        try:
            return AESGCM(key).decrypt(_b64d(nonce), _b64d(ct), aad.encode()).decode()
        except (InvalidTag, binascii.Error, ValueError) as exc:
            raise TokenDecryptError("stored value failed authentication") from exc


def _split(envelope: str) -> tuple[str, str, str, str]:
    parts = envelope.split(".")
    if len(parts) != 4:
        raise TokenDecryptError("malformed envelope")
    return parts[0], parts[1], parts[2], parts[3]


def key_id_of(envelope: str) -> str:
    return _split(envelope)[1]


def parse_key_ring(raw: str | None, active: str | None, session_secret: str) -> KeyRing:
    if not raw or not raw.strip():
        raise TokenKeyUnavailable("TOKEN_ENCRYPTION_KEYS is not set (run scripts/bootstrap-env.sh)")
    keys: dict[str, bytes] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        kid, sep, material = item.partition(":")
        if not sep or not _KEY_ID.match(kid):
            raise TokenKeyUnavailable("TOKEN_ENCRYPTION_KEYS entries must look like '<id>:<base64url key>'")
        if material == session_secret:
            raise TokenKeyUnavailable("a token key must not reuse SESSION_SECRET")
        try:
            key = _b64d(material)
        except (binascii.Error, ValueError) as exc:
            raise TokenKeyUnavailable(f"key '{kid}' is not valid base64url") from exc
        if len(key) != 32:
            raise TokenKeyUnavailable(f"key '{kid}' must decode to 32 bytes")
        if kid in keys:
            raise TokenKeyUnavailable(f"key id '{kid}' is listed twice")
        keys[kid] = key
    if not keys:
        raise TokenKeyUnavailable("TOKEN_ENCRYPTION_KEYS has no keys")
    if not active:
        raise TokenKeyUnavailable("TOKEN_ENCRYPTION_ACTIVE_KEY is not set")
    if active not in keys:
        raise TokenKeyUnavailable("TOKEN_ENCRYPTION_ACTIVE_KEY names a key that is not configured")
    return KeyRing(keys=keys, active=active)


def get_key_ring() -> KeyRing:
    s = get_settings()
    raw = s.token_encryption_keys.get_secret_value() if s.token_encryption_keys else None
    return parse_key_ring(raw, s.token_encryption_active_key, s.session_secret.get_secret_value())


def new_key_material() -> str:
    return _b64e(os.urandom(32))


def aad_for(purpose: str, client_id: object, row_id: object) -> str:
    return f"flipos:{purpose}:{client_id}:{row_id}"
