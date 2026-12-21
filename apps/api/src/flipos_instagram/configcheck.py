"""``flipos config-check``: what is missing or invalid, by variable name, never a value.

Works even when the configuration is so incomplete that the services refuse to start. It reads this process's
environment only and sends nothing. The commands that do contact a provider are separate and explicit: ``r2-check``
and ``meta-check``. Neither of them publishes anything.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import uuid
from dataclasses import dataclass
from datetime import timedelta

from pydantic import ValidationError, model_validator

from .settings import LIVE_AUTHORIZATION_PHRASE, Settings, _https_origin, _secret

PLACEHOLDER = "__generated_by_bootstrap__"


class _Lenient(Settings):
    """The same variables without the start-up refusals, so everything can be listed in one go."""

    @model_validator(mode="after")
    def _guards(self) -> _Lenient:
        return self


@dataclass
class Line:
    section: str
    ok: bool
    text: str


def _field_errors(e: ValidationError) -> list[str]:
    out = []
    for err in e.errors(include_input=False, include_url=False, include_context=False):
        name = ".".join(str(x) for x in err["loc"])
        msg = str(err["msg"]).removeprefix("Value error, ")
        out.append(f"{name}: {msg}" if name else msg)
    return out


def collect() -> tuple[list[Line], list[str], bool]:
    """(lines, start-up refusals, real publishing ready)."""
    refusals: list[str] = []
    try:
        Settings()  # type: ignore[call-arg]
    except ValidationError as e:
        refusals = _field_errors(e)
    try:
        s = _Lenient()  # type: ignore[call-arg]
    except ValidationError as e:
        return [Line("Core", False, m) for m in _field_errors(e)], refusals, False
    prod, live = s.environment == "production", s.instagram_provider_mode == "live"
    lines: list[Line] = []

    def add(section: str, ok: bool, good: str, bad: str) -> None:
        lines.append(Line(section, ok, good if ok else bad))

    add("Core", True, f"APP_ENV is {s.environment}", "")
    if prod:
        add("Core", s.cookie_secure, "COOKIE_SECURE is on", "COOKIE_SECURE must be true in production")
        add("Core", _https_origin(s.public_web_origin), "PUBLIC_WEB_ORIGIN is an https origin",
            "PUBLIC_WEB_ORIGIN must be the public https:// address")
        add("Core", not _secret(s.local_user_password), "LOCAL_USER_PASSWORD is not set (correct for production)",
            "LOCAL_USER_PASSWORD is a development sample login: remove it")
    add("Core", s.public_web_origin.rstrip("/") in s.cors_origins, "CORS_ORIGINS includes PUBLIC_WEB_ORIGIN",
        "CORS_ORIGINS must include PUBLIC_WEB_ORIGIN")
    left = [n for n, v in os.environ.items() if v == PLACEHOLDER]
    add("Core", not left, "No generated secret is still a placeholder",
        f"Still a placeholder: {', '.join(sorted(left))}. Run scripts/bootstrap-env.sh")
    keys_ok, why = True, ""
    from .services.crypto import TokenKeyUnavailable, parse_key_ring
    try:
        parse_key_ring(_secret(s.token_encryption_keys), s.token_encryption_active_key, _secret(s.session_secret))
    except TokenKeyUnavailable as e:
        keys_ok, why = False, str(e)
    add("Core", keys_ok, "TOKEN_ENCRYPTION_KEYS / TOKEN_ENCRYPTION_ACTIVE_KEY are usable", f"Token encryption: {why}")

    if s.storage_backend == "r2":
        problems = s.r2_problems()
        for p in problems:
            add("Cloudflare R2", False, "", p)
        if not problems:
            add("Cloudflare R2", True, "R2_ACCOUNT_ID, R2_BUCKET and the access keys are set. Verify them with: "
                "flipos r2-check", "")
    else:
        add("Cloudflare R2", not (prod or live), "STORAGE_BACKEND is local (R2 is not used)",
            "STORAGE_BACKEND must be r2 for live Instagram: Meta has to fetch the media")
        add("Cloudflare R2", bool(_secret(s.media_signing_key)), "MEDIA_SIGNING_KEY is set", "MEDIA_SIGNING_KEY is not set")

    if live:
        problems = s.meta_problems()
        for p in problems:
            add("Meta", False, "", p)
        if not problems:
            add("Meta", True, "META_APP_ID and META_APP_SECRET are set. Verify them with: flipos meta-check", "")
        add("Meta", True, f"Register exactly this OAuth redirect address in the Meta app: {s.oauth_callback_url}", "")
    else:
        add("Meta", not prod, f"INSTAGRAM_PROVIDER_MODE is {s.instagram_provider_mode} (no real Instagram account is used)",
            "INSTAGRAM_PROVIDER_MODE must be live to connect real accounts")

    todo = s.live_publish_problems()
    ready = not todo and s.live_publishing_enabled
    if ready:
        add("Real publishing", True, "LIVE_PUBLISHING_ENABLED is on and nothing is missing", "")
    else:
        add("Real publishing", True, f"LIVE_PUBLISHING_ENABLED is {'on' if s.live_publishing_enabled else 'off'}: "
            "nothing is published to Instagram", "")
        for p in todo:
            add("Real publishing", False, "", f"Needed before it can be switched on: {p}")
    add("Real publishing", True, f"Approved destinations listed: {len(s.live_approved_account_ids)}", "")
    add("Audio", True, f"Uploaded music: up to {s.audio_max_bytes // (1024 * 1024)} MB and "
        f"{s.audio_max_duration_seconds // 60} minutes per file", "")
    add("Audio", True, f"Instagram's own audio is {'on' if s.instagram_native_audio_enabled else 'off'} "
        "(INSTAGRAM_NATIVE_AUDIO_ENABLED; optional)", "")
    return lines, refusals, ready


def run(require: str) -> int:
    """Exit 0: the services start and, with ``--require live``, real publishing is ready. 1: something is missing."""
    lines, refusals, ready = collect()
    section = None
    for ln in lines:
        if ln.section != section:
            section = ln.section
            print(f"\n{section}")
        print(f"  {'ok     ' if ln.ok else 'MISSING'}  {ln.text}")
    print()
    if refusals:
        print("The services will refuse to start:")
        for r in refusals:
            print(f"  - {r}")
        return 1
    if require == "live" and not ready:
        print(f"Not ready for real publishing. The authorization phrase is '{LIVE_AUTHORIZATION_PHRASE}'.")
        return 1
    print("The services can start with this configuration."
          + (" Real publishing is ready to run." if ready else " Real publishing stays off."))
    return 0


# ------------------------------------------------------------------------------------------ live checks
def r2_check(http=None, storage=None) -> int:
    """Real round trip in the configured bucket with a tiny temporary object: signed upload, stored metadata, signed
    ranged read, refusal of an unsigned read, deletion."""
    import httpx

    from .media import clock
    from .media import storage as st
    from .settings import get_settings
    s = get_settings()
    if storage is None:
        if s.storage_backend != "r2" or s.r2_problems():
            print("r2-check: R2 is not configured. Run: flipos config-check")
            return 1
        storage = st.get_storage()
    key = st.staging_key(uuid.uuid4(), uuid.uuid4())
    body = b"publishflow r2-check " + hashlib.sha256(os.urandom(16)).hexdigest().encode()
    http = http or httpx.Client(timeout=15, follow_redirects=False, trust_env=False)
    step = "signed upload"
    try:
        exp = clock.now() + timedelta(seconds=120)
        put = storage.presign_put(upload_id=uuid.uuid4(), key=key, content_type="image/jpeg", content_length=len(body),
                                  expires_at=exp)
        r = http.put(put.url, content=body, headers=put.headers)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"HTTP {r.status_code}")
        print("  ok       signed upload")
        step = "stored size and type"
        if storage.head(key) != (len(body), "image/jpeg"):
            raise RuntimeError("the stored object is different")
        print("  ok       stored size and type")
        step = "signed read"
        url = storage.presign_get(asset_id=uuid.uuid4(), key=key, content_type="image/jpeg", expires_at=exp)
        r = http.get(url, headers={"Range": "bytes=0-9"})
        if r.status_code != 206 or r.content != body[:10]:
            raise RuntimeError(f"HTTP {r.status_code}")
        print("  ok       signed ranged read (what Meta will use)")
        step = "private bucket"
        if http.get(storage.object_url(key)).status_code < 400:
            raise RuntimeError("the object can be read without a signature; the bucket must stay private")
        print("  ok       unsigned read refused")
        step = "deletion"
        storage.delete(key)
        if storage.stat(key) is not None:
            raise RuntimeError("the object is still there")
        print("  ok       deletion")
    except (st.StorageError, httpx.HTTPError, RuntimeError) as e:
        detail = str(e) if isinstance(e, RuntimeError) else type(e).__name__   # never a URL
        print(f"  FAILED   {step}: {detail}")
        with contextlib.suppress(st.StorageError):
            storage.delete(key)
        return 1
    print("r2-check: the bucket works. Browser uploads also need the CORS rule: flipos r2-cors")
    return 0


def r2_cors(apply: bool) -> int:
    import json

    from .media import storage as st
    from .settings import get_settings
    rules = st.browser_cors_rules(get_settings().public_web_origin)
    print(json.dumps(rules, indent=2))
    if not apply:
        print("Paste this in Cloudflare: R2 > your bucket > Settings > CORS policy. Or run again with --apply and an "
              "access key that may administer the bucket.")
        return 0
    try:
        storage = st.get_storage()
        if not isinstance(storage, st.R2Storage):
            print("r2-cors: STORAGE_BACKEND is not r2")
            return 1
        storage.set_cors(rules)
    except st.StorageError as e:
        print(f"r2-cors: not applied ({e.code}). The access key may only read and write objects: paste the rule instead.")
        return 1
    print("r2-cors: applied")
    return 0


def meta_check(adapter=None) -> int:
    """Ask Meta whether the app id and secret belong together. Reads nothing about any account."""
    from .providers import registry
    from .providers.base import ProviderError
    from .settings import get_settings
    s = get_settings()
    if s.instagram_provider_mode != "live":
        print("meta-check: INSTAGRAM_PROVIDER_MODE is not live. Run: flipos config-check")
        return 1
    try:
        (adapter or registry.get_adapter()).check_app()
    except ProviderError as e:
        print(f"meta-check: FAILED ({e.category}). Check META_APP_ID and META_APP_SECRET.")
        return 1
    print(f"meta-check: Meta accepted the app id and secret.\nRedirect address to register: {s.oauth_callback_url}")
    return 0
