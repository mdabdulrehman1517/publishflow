from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .settings import get_settings

_hasher = PasswordHasher()
SESSION_COOKIE = "flipos_session"
CSRF_HEADER = "X-CSRF-Token"
MIN_PASSWORD_LENGTH = 12


def hash_password(password: str) -> str:
    return _hasher.hash(password)


# Verified against when the account does not exist, so response time does not reveal accounts.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def verify_password(password: str, stored_hash: str | None) -> bool:
    try:
        return _hasher.verify(stored_hash or _DUMMY_HASH, password) and stored_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def _key() -> bytes:
    return get_settings().session_secret.get_secret_value().encode()


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    return hmac.new(_key(), b"session:" + token.encode(), hashlib.sha256).hexdigest()


def csrf_token_for(session_id: object) -> str:
    return hmac.new(_key(), f"csrf:{session_id}".encode(), hashlib.sha256).hexdigest()


def csrf_matches(session_id: object, supplied: str | None) -> bool:
    return bool(supplied) and hmac.compare_digest(csrf_token_for(session_id), supplied)  # type: ignore[arg-type]


class RateLimiter:
    """Sliding-window limiter, in process memory.

    Limit: per worker process, resets on restart. Fine for the single local API container; a shared
    store (Redis) replaces it when Redis arrives with the worker phase.
    """

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: int = 60) -> int | None:
        """Return None if allowed, else seconds until a slot frees up."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] >= window_seconds:
                q.popleft()
            if len(q) >= limit:
                return max(1, int(window_seconds - (now - q[0])) + 1)
            q.append(now)
            if len(self._hits) > 10_000:  # bound memory
                for k in [k for k, v in self._hits.items() if not v]:
                    del self._hits[k]
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = RateLimiter()
