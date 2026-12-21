from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CALLBACK_PATH = "/api/instagram/callback"
LIVE_AUTHORIZATION_PHRASE = "publish-to-approved-accounts"
R2_ACCOUNT_RE = re.compile(r"^[0-9a-f]{32}$")
# Railway's private S3 buckets: no account id, and the bucket name is part of the host.
RAILWAY_BUCKET_ENDPOINT = "https://t3.storageapi.dev"
R2_ENDPOINT_RE = re.compile(r"^https://([0-9a-f]{32})(?:\.(?:eu|us|fedramp))?\.r2\.cloudflarestorage\.com/?$")
R2_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
META_APP_ID_RE = re.compile(r"^[0-9]{5,30}$")


def _secret(v: SecretStr | None) -> str:
    return v.get_secret_value() if v is not None else ""


def _https_origin(url: str) -> bool:
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    return u.scheme == "https" and bool(u.hostname) and u.path in ("", "/") and not u.query


class Settings(BaseSettings):
    """Process configuration, read from the environment only (never from source)."""

    # hide_input_in_errors: a startup error names the variable and the problem, never the value.
    model_config = SettingsConfigDict(env_file=None, extra="ignore", populate_by_name=True,
                                      hide_input_in_errors=True)

    environment: Literal["development", "test", "production"] = Field(
        default="development", alias="APP_ENV"
    )
    database_url: str = Field(alias="DATABASE_URL")
    session_secret: SecretStr = Field(alias="SESSION_SECRET", min_length=32)
    cors_origins_raw: str = Field(default="http://localhost:3000", alias="CORS_ORIGINS")
    cookie_secure: bool = Field(default=False, alias="COOKIE_SECURE")
    session_ttl_hours: int = Field(default=12, alias="SESSION_TTL_HOURS", ge=1, le=24 * 30)
    max_caption_chars: int = Field(default=10_000, alias="MAX_CAPTION_CHARS", ge=1)
    login_rate_limit_per_minute: int = Field(default=10, alias="LOGIN_RATE_LIMIT_PER_MINUTE", ge=1)
    mutation_rate_limit_per_minute: int = Field(
        default=120, alias="MUTATION_RATE_LIMIT_PER_MINUTE", ge=1
    )
    idempotency_ttl_hours: int = Field(default=24, alias="IDEMPOTENCY_TTL_HOURS", ge=1)
    db_connect_timeout_seconds: int = Field(default=3, alias="DB_CONNECT_TIMEOUT_SECONDS", ge=1)

    # Development seed only. Never defaulted, never logged.
    local_user_email: str = Field(default="local.operator@example.test", alias="LOCAL_USER_EMAIL")
    local_user_password: SecretStr | None = Field(default=None, alias="LOCAL_USER_PASSWORD")

    # Master switch for REAL Instagram publishing, default OFF. Turning it on with anything missing is refused
    # at startup (see live_publish_problems); it never falls back to the simulator.
    live_publishing_enabled: bool = Field(default=False, alias="LIVE_PUBLISHING_ENABLED")

    migrations_dir: Path = Field(
        default=Path(__file__).resolve().parents[2] / "migrations", alias="MIGRATIONS_DIR"
    )

    # --- Instagram account connection (Prompt 2) -------------------------------------------------
    # disabled (default): no provider code runs. simulated: talks ONLY to the local simulator
    # (devtools/meta_sim), never allowed in production. live: Meta Facebook Login (docs/instagram/live-meta.md);
    # connecting an account does not allow publishing, which needs LIVE_PUBLISHING_ENABLED as well.
    instagram_provider_mode: Literal["disabled", "simulated", "live"] = Field(
        default="disabled", alias="INSTAGRAM_PROVIDER_MODE"
    )
    # Browser-reachable origin of the web app. The OAuth redirect URI is built from this, never from
    # request headers or Compose service names.
    public_web_origin: str = Field(default="http://localhost:3000", alias="PUBLIC_WEB_ORIGIN")
    sim_public_url: str = Field(default="http://localhost:8020", alias="SIM_PUBLIC_URL")  # browser
    sim_internal_url: str = Field(default="http://meta-sim:8020", alias="SIM_INTERNAL_URL")  # server
    sim_client_id: str = Field(default="flipos-local-sim", alias="SIM_CLIENT_ID")
    sim_client_secret: SecretStr | None = Field(default=None, alias="SIM_CLIENT_SECRET")
    # Real Meta app credentials: used only with INSTAGRAM_PROVIDER_MODE=live, refused with the simulator.
    meta_app_id: str | None = Field(default=None, alias="META_APP_ID")
    meta_app_secret: SecretStr | None = Field(default=None, alias="META_APP_SECRET")
    # Only the Facebook Login product (Instagram account linked to a Page) is implemented. Instagram Login uses
    # another host, scopes and token type and is refused rather than mixed in.
    meta_login_product: str = Field(default="facebook_login", alias="META_LOGIN_PRODUCT")
    # Optional: the callback registered in the Meta app. It must equal PUBLIC_WEB_ORIGIN + /api/instagram/callback.
    meta_oauth_callback_url: str = Field(default="", alias="META_OAUTH_CALLBACK_URL")
    # Comma-separated numeric Instagram professional account ids that real posts may be published to.
    live_approved_account_ids_raw: str = Field(default="", alias="LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS")
    # A deliberate second key: must be exactly LIVE_AUTHORIZATION_PHRASE before real publishing can start.
    live_publishing_authorization: str = Field(default="", alias="LIVE_PUBLISHING_AUTHORIZATION")
    # Stories are documented for Business (not Creator) accounts and the API does not expose which one an account
    # is, so an operator confirms it.
    instagram_stories_enabled: bool = Field(default=False, alias="INSTAGRAM_STORIES_ENABLED")
    # Instagram's own audio library on Reels. Off until verified against the company's app and account.
    instagram_native_audio_enabled: bool = Field(default=False, alias="INSTAGRAM_NATIVE_AUDIO_ENABLED")
    # Token encryption: "k2:<base64url 32 bytes>,k1:<...>". Separate from SESSION_SECRET.
    # Parsed lazily (services/crypto.py) so a missing/bad key fails closed for connection
    # operations only; sign-in, drafts and readiness keep working.
    token_encryption_keys: SecretStr | None = Field(default=None, alias="TOKEN_ENCRYPTION_KEYS")
    token_encryption_active_key: str | None = Field(default=None, alias="TOKEN_ENCRYPTION_ACTIVE_KEY")
    provider_http_timeout_seconds: float = Field(default=3.0, alias="PROVIDER_HTTP_TIMEOUT_SECONDS", gt=0, le=30)
    discovery_max_pages: int = Field(default=10, alias="DISCOVERY_MAX_PAGES", ge=1, le=100)
    discovery_deadline_seconds: float = Field(default=10.0, alias="DISCOVERY_DEADLINE_SECONDS", gt=0, le=60)
    oauth_attempt_ttl_seconds: int = Field(default=600, alias="OAUTH_ATTEMPT_TTL_SECONDS", ge=30, le=3600)
    selection_ttl_seconds: int = Field(default=600, alias="SELECTION_TTL_SECONDS", ge=30, le=3600)
    health_check_attempts: int = Field(default=3, alias="HEALTH_CHECK_ATTEMPTS", ge=1, le=10)
    health_retry_backoff_seconds: float = Field(default=0.5, alias="HEALTH_RETRY_BACKOFF_SECONDS", ge=0, le=10)

    # --- Media uploads (Prompt 3) -------------------------------------------------------------------
    # local: private Docker volume + a signed, bounded streaming PUT endpoint in this API.
    # r2: private Cloudflare R2 bucket via the S3 API. A misconfigured r2 backend fails closed; it never
    # falls back to disk.
    storage_backend: Literal["local", "r2"] = Field(default="local", alias="STORAGE_BACKEND")
    media_root: Path = Field(default=Path("/data/media"), alias="MEDIA_ROOT")
    # HMAC key for local upload/delivery capabilities. Separate from SESSION_SECRET; missing = uploads off.
    media_signing_key: SecretStr | None = Field(default=None, alias="MEDIA_SIGNING_KEY")
    # Browser-reachable origin that signed local PUT URLs point at (never a Compose service name).
    media_public_base_url: str = Field(default="http://localhost:3000", alias="MEDIA_PUBLIC_BASE_URL")
    media_upload_ttl_seconds: int = Field(default=900, alias="MEDIA_UPLOAD_TTL_SECONDS", ge=30, le=3600)
    media_complete_grace_seconds: int = Field(default=600, alias="MEDIA_COMPLETE_GRACE_SECONDS", ge=0, le=3600)
    # Local demo limits (bytes / pixels). NOT provider facts: see docs/instagram/media.md.
    media_max_image_bytes: int = Field(default=8 * 1024 * 1024, alias="MEDIA_MAX_IMAGE_BYTES", ge=1)
    media_max_video_bytes: int = Field(default=100 * 1024 * 1024, alias="MEDIA_MAX_VIDEO_BYTES", ge=1)
    media_max_pixels: int = Field(default=40_000_000, alias="MEDIA_MAX_PIXELS", ge=1)
    media_client_quota_bytes: int = Field(default=1024 * 1024 * 1024, alias="MEDIA_CLIENT_QUOTA_BYTES", ge=1)
    media_max_open_uploads: int = Field(default=20, alias="MEDIA_MAX_OPEN_UPLOADS", ge=1)
    media_uploads_per_minute: int = Field(default=30, alias="MEDIA_UPLOADS_PER_MINUTE", ge=1)
    carousel_max_items: int = Field(default=10, alias="CAROUSEL_MAX_ITEMS", ge=2, le=50)
    # Worker sandbox and queue.
    media_probe_timeout_seconds: float = Field(default=30.0, alias="MEDIA_PROBE_TIMEOUT_SECONDS", gt=0, le=600)
    media_probe_memory_mb: int = Field(default=1024, alias="MEDIA_PROBE_MEMORY_MB", ge=64)
    media_probe_cpu_seconds: int = Field(default=60, alias="MEDIA_PROBE_CPU_SECONDS", ge=1)
    media_job_lease_seconds: int = Field(default=120, alias="MEDIA_JOB_LEASE_SECONDS", ge=5)
    media_job_max_attempts: int = Field(default=3, alias="MEDIA_JOB_MAX_ATTEMPTS", ge=1, le=10)
    media_worker_poll_seconds: float = Field(default=1.0, alias="MEDIA_WORKER_POLL_SECONDS", gt=0)
    media_scratch_dir: Path = Field(default=Path("/tmp/flipos-media"), alias="MEDIA_SCRATCH_DIR")
    # Cleanup and retention.
    media_cleanup_grace_hours: float = Field(default=24.0, alias="MEDIA_CLEANUP_GRACE_HOURS", ge=0)
    media_cancelled_retention_days: float = Field(default=30.0, alias="MEDIA_CANCELLED_RETENTION_DAYS", ge=0)
    # Future delivery (fresh, time-limited access generated at preparation time).
    media_delivery_ttl_seconds: int = Field(default=900, alias="MEDIA_DELIVERY_TTL_SECONDS", ge=30, le=7 * 86400)
    # Cloudflare R2 (backend-only placeholders; never sent to the browser).
    r2_account_id: str | None = Field(default=None, alias="R2_ACCOUNT_ID")
    r2_access_key_id: str | None = Field(default=None, alias="R2_ACCESS_KEY_ID")
    r2_secret_access_key: SecretStr | None = Field(default=None, alias="R2_SECRET_ACCESS_KEY")
    r2_bucket: str | None = Field(default=None, alias="R2_BUCKET")
    r2_endpoint: str | None = Field(default=None, alias="R2_ENDPOINT")  # optional: jurisdiction endpoints

    # --- Uploaded music and audio mixing (FFmpeg in the media worker) -------------------------------------------
    audio_max_bytes: int = Field(default=30 * 1024 * 1024, alias="AUDIO_MAX_BYTES", ge=1024, le=500 * 1024 * 1024)
    audio_max_duration_seconds: int = Field(default=600, alias="AUDIO_MAX_DURATION_SECONDS", ge=1, le=3600)
    audio_render_timeout_seconds: float = Field(default=300.0, alias="AUDIO_RENDER_TIMEOUT_SECONDS", gt=0, le=3600)
    audio_render_cpu_seconds: int = Field(default=600, alias="AUDIO_RENDER_CPU_SECONDS", ge=1, le=7200)
    audio_render_memory_mb: int = Field(default=1280, alias="AUDIO_RENDER_MEMORY_MB", ge=128)
    audio_render_max_open: int = Field(default=5, alias="AUDIO_RENDER_MAX_OPEN", ge=1, le=100)

    # --- Prompt 4: scheduling and monthly import (saved schedules only; nothing is dispatched) ---
    schedule_min_lead_seconds: int = Field(default=300, alias="SCHEDULE_MIN_LEAD_SECONDS", ge=0, le=86400)
    schedule_max_horizon_days: int = Field(default=400, alias="SCHEDULE_MAX_HORIZON_DAYS", ge=1, le=3650)
    import_max_rows: int = Field(default=400, alias="IMPORT_MAX_ROWS", ge=1, le=5000)
    import_max_bytes: int = Field(default=1024 * 1024, alias="IMPORT_MAX_BYTES", ge=1024, le=16 * 1024 * 1024)
    import_max_field_chars: int = Field(default=4000, alias="IMPORT_MAX_FIELD_CHARS", ge=100, le=100_000)
    import_max_upload_set: int = Field(default=500, alias="IMPORT_MAX_UPLOAD_SET", ge=1, le=5000)
    import_preview_ttl_minutes: int = Field(default=30, alias="IMPORT_PREVIEW_TTL_MINUTES", ge=1, le=24 * 60)

    # --- Prompt 5: durable background dispatch (local preparation + due handoff; no provider writes) --
    # Master switch, default OFF. Off: sweep/relay/watchdog/worker processes start, report "disabled" in
    # their heartbeat and do nothing. Drafts, scheduling and media never depend on it or on Redis.
    dispatch_enabled: bool = Field(default=False, alias="DISPATCH_ENABLED")
    # Broker. Contains a password: SecretStr, never logged (Celery's own banner masks it too).
    dispatch_broker_url: SecretStr | None = Field(default=None, alias="DISPATCH_BROKER_URL")
    dispatch_broker_prefix: str = Field(default="flipos:dispatch:", alias="DISPATCH_BROKER_PREFIX",
                                        pattern=r"^[a-z0-9:_-]{1,40}$")
    dispatch_queue: str = Field(default="flipos.dispatch", alias="DISPATCH_QUEUE", pattern=r"^[a-z0-9._-]{1,60}$")
    # Loop intervals (seconds) and bounded batches.
    dispatch_sweep_interval: float = Field(default=2.0, alias="DISPATCH_SWEEP_INTERVAL", gt=0, le=60)
    dispatch_relay_interval: float = Field(default=0.5, alias="DISPATCH_RELAY_INTERVAL", gt=0, le=60)
    dispatch_watchdog_interval: float = Field(default=5.0, alias="DISPATCH_WATCHDOG_INTERVAL", gt=0, le=300)
    dispatch_sweep_batch: int = Field(default=50, alias="DISPATCH_SWEEP_BATCH", ge=1, le=1000)
    dispatch_sweep_per_client: int = Field(default=10, alias="DISPATCH_SWEEP_PER_CLIENT", ge=1, le=1000)
    dispatch_relay_batch: int = Field(default=50, alias="DISPATCH_RELAY_BATCH", ge=1, le=1000)
    # Fairness: at most this many delivered-but-unfinished actions per client (and per destination
    # account) are handed to the broker at a time; the rest wait in PostgreSQL, not in Redis.
    dispatch_inflight_per_client: int = Field(default=4, alias="DISPATCH_INFLIGHT_PER_CLIENT", ge=1, le=1000)
    # Leases and deadlines. The worker lease must exceed the bounded preparation time.
    dispatch_lease_seconds: int = Field(default=30, alias="DISPATCH_LEASE_SECONDS", ge=5, le=3600)
    dispatch_relay_lease_seconds: int = Field(default=15, alias="DISPATCH_RELAY_LEASE_SECONDS", ge=2, le=600)
    # A message marked sent but not claimed within this many seconds is treated as lost and re-armed.
    dispatch_delivery_deadline_seconds: int = Field(default=60, alias="DISPATCH_DELIVERY_DEADLINE_SECONDS",
                                                    ge=2, le=3600)
    dispatch_max_deliveries: int = Field(default=8, alias="DISPATCH_MAX_DELIVERIES", ge=1, le=50)
    dispatch_max_attempts: int = Field(default=4, alias="DISPATCH_MAX_ATTEMPTS", ge=1, le=20)
    dispatch_backoff_base_seconds: float = Field(default=5.0, alias="DISPATCH_BACKOFF_BASE_SECONDS", ge=0, le=3600)
    dispatch_backoff_max_seconds: float = Field(default=300.0, alias="DISPATCH_BACKOFF_MAX_SECONDS", ge=0, le=86400)
    # Lateness: an unsent post whose due instant + grace has passed becomes MISSED (inclusive deadline:
    # a handoff AT exactly due + grace is still allowed; one microsecond later is missed).
    dispatch_late_grace_seconds: int = Field(default=600, alias="DISPATCH_LATE_GRACE_SECONDS", ge=0, le=86400)
    # Local preparation lead per format (seconds before due). LOCAL ONLY: not measured against Meta.
    dispatch_prepare_lead_image: int = Field(default=120, alias="DISPATCH_PREPARE_LEAD_IMAGE", ge=0, le=86400)
    dispatch_prepare_lead_carousel: int = Field(default=600, alias="DISPATCH_PREPARE_LEAD_CAROUSEL", ge=0, le=86400)
    dispatch_prepare_lead_video: int = Field(default=900, alias="DISPATCH_PREPARE_LEAD_VIDEO", ge=0, le=86400)
    # Bounded simulated preparation work per item (makes video/carousel preparation measurably slower).
    dispatch_sim_prepare_ms_per_video: int = Field(default=50, alias="DISPATCH_SIM_PREPARE_MS_PER_VIDEO", ge=0,
                                                   le=60_000)
    dispatch_task_time_limit: int = Field(default=60, alias="DISPATCH_TASK_TIME_LIMIT", ge=5, le=3600)
    # Periodic connection health (simulated profile only; uses the Prompt 2 health service).
    dispatch_health_interval: float = Field(default=300.0, alias="DISPATCH_HEALTH_INTERVAL", ge=1, le=86400)
    # Test/demo-only fault injection. Refused when APP_ENV=production (see _guards).
    dispatch_fault_injection: bool = Field(default=False, alias="DISPATCH_FAULT_INJECTION")
    dispatch_fault_file: Path | None = Field(default=None, alias="DISPATCH_FAULT_FILE")

    # --- Prompt 6: simulated publishing through the LOCAL HTTP simulator (default OFF) ---------------
    # Requires DISPATCH_ENABLED, INSTAGRAM_PROVIDER_MODE=simulated, APP_ENV development|test, local
    # storage and a trusted internal media origin (see publish_config_problem). It never enables a real
    # publication: the live adapter cannot be constructed in this phase under any flag combination.
    publish_simulation_enabled: bool = Field(default=False, alias="PUBLISH_SIMULATION_ENABLED")
    # Compose-internal origin the SIMULATOR uses to fetch delivery URLs (exact scheme/host/port). Browser
    # URLs keep MEDIA_PUBLIC_BASE_URL. Empty = publishing idles with a visible reason.
    media_internal_base_url: str = Field(default="", alias="MEDIA_INTERNAL_BASE_URL")
    # Provisional contract version used to shape requests (simulated host only in this phase).
    publish_graph_version: str = Field(default="v27.0", alias="PUBLISH_GRAPH_VERSION", pattern=r"^v\d{1,3}\.\d$")
    # Early provider preparation: container work may start once the post is PREPARED (before due); the
    # final publish never opens before the database due instant.
    publish_early_provider_prepare: bool = Field(default=True, alias="PUBLISH_EARLY_PROVIDER_PREPARE")
    publish_poll_interval_seconds: float = Field(default=15.0, alias="PUBLISH_POLL_INTERVAL_SECONDS", ge=0.1, le=600)
    publish_max_polls: int = Field(default=40, alias="PUBLISH_MAX_POLLS", ge=1, le=500)
    publish_max_container_builds: int = Field(default=3, alias="PUBLISH_MAX_CONTAINER_BUILDS", ge=1, le=10)
    publish_reconcile_interval_seconds: float = Field(default=60.0, alias="PUBLISH_RECONCILE_INTERVAL_SECONDS",
                                                      ge=0.1, le=86400)
    publish_reconcile_max_reads: int = Field(default=5, alias="PUBLISH_RECONCILE_MAX_READS", ge=1, le=100)
    publish_quota_max_age_seconds: float = Field(default=60.0, alias="PUBLISH_QUOTA_MAX_AGE_SECONDS", ge=1, le=3600)
    publish_quota_defer_seconds: float = Field(default=60.0, alias="PUBLISH_QUOTA_DEFER_SECONDS", ge=0.5, le=3600)
    publish_http_connect_timeout: float = Field(default=2.0, alias="PUBLISH_HTTP_CONNECT_TIMEOUT", gt=0, le=30)
    publish_http_read_timeout: float = Field(default=10.0, alias="PUBLISH_HTTP_READ_TIMEOUT", gt=0, le=120)
    publish_http_total_deadline: float = Field(default=20.0, alias="PUBLISH_HTTP_TOTAL_DEADLINE", gt=0, le=300)

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins_raw.split(",") if o.strip()]

    @property
    def provider_enabled(self) -> bool:
        return self.instagram_provider_mode != "disabled"

    @property
    def live_approved_account_ids(self) -> frozenset[str]:
        return frozenset(x.strip() for x in self.live_approved_account_ids_raw.split(",") if x.strip())

    @property
    def oauth_callback_url(self) -> str:
        return self.public_web_origin.rstrip("/") + CALLBACK_PATH

    @property
    def publish_target(self) -> str:
        """The one environment this process may publish to. Never both."""
        return "live" if self.instagram_provider_mode == "live" else "simulated"

    def r2_problems(self) -> list[str]:
        """Missing or malformed R2 settings, by variable name (never a value)."""
        out = [f"{name} is not set" for name, v in (
            ("R2_BUCKET", self.r2_bucket), ("R2_ACCESS_KEY_ID", self.r2_access_key_id),
            ("R2_SECRET_ACCESS_KEY", _secret(self.r2_secret_access_key))) if not (v or "").strip()]
        account, endpoint = (self.r2_account_id or "").strip(), (self.r2_endpoint or "").strip()
        railway = endpoint.rstrip("/") == RAILWAY_BUCKET_ENDPOINT
        if not account and not railway:
            out.append("R2_ACCOUNT_ID is not set")
        elif account and not R2_ACCOUNT_RE.match(account):
            out.append("R2_ACCOUNT_ID must be the 32-character hexadecimal account id")
        if endpoint and not railway:
            m = R2_ENDPOINT_RE.match(endpoint)
            if not m:
                out.append("R2_ENDPOINT must be https://<account id>[.eu|.us|.fedramp].r2.cloudflarestorage.com with no path, "
                           f"or {RAILWAY_BUCKET_ENDPOINT} (Railway bucket)")
            elif account and m.group(1) != account:
                out.append("R2_ENDPOINT and R2_ACCOUNT_ID name different accounts")
        if (self.r2_bucket or "").strip() and not R2_BUCKET_RE.match((self.r2_bucket or "").strip()):
            out.append("R2_BUCKET is not a valid bucket name (3-63 lowercase letters, digits or hyphens)")
        return out

    def meta_problems(self) -> list[str]:
        """Missing or malformed Meta settings, by variable name (never a value)."""
        out = []
        if self.meta_login_product != "facebook_login":
            out.append("META_LOGIN_PRODUCT must be facebook_login (the only implemented product)")
        if not META_APP_ID_RE.match((self.meta_app_id or "").strip()):
            out.append("META_APP_ID is not set" if not (self.meta_app_id or "").strip()
                       else "META_APP_ID must be the numeric app id")
        secret = _secret(self.meta_app_secret).strip()
        if not secret:
            out.append("META_APP_SECRET is not set")
        elif len(secret) < 16:
            out.append("META_APP_SECRET is too short to be an app secret")
        if self.meta_oauth_callback_url.strip() and self.meta_oauth_callback_url.strip() != self.oauth_callback_url:
            out.append(f"META_OAUTH_CALLBACK_URL must equal PUBLIC_WEB_ORIGIN + {CALLBACK_PATH}")
        return out

    def _dispatch_problem_code(self) -> str | None:
        if not self.dispatch_enabled:
            return "dispatch_disabled"
        url = _secret(self.dispatch_broker_url).strip()
        try:
            parts = urlsplit(url)
        except ValueError:
            return "broker_not_configured"
        if parts.scheme not in ("redis", "rediss") or not parts.hostname or not parts.password:
            return "broker_not_configured"   # e.g. REDIS_PASSWORD missing: redis://:@redis:6379/0
        return None

    def live_publish_problems(self) -> list[str]:
        """Everything that still blocks REAL publishing, by variable name. Static configuration only: the
        connected account, its permissions, the dispatcher and storage are checked again at run time.
        The broker is reported by the dispatch services, which are the only ones that receive its URL."""
        out = []
        if self.environment == "development":
            out.append("APP_ENV must be production")
        if self.instagram_provider_mode != "live":
            out.append("INSTAGRAM_PROVIDER_MODE must be live")
        out += self.meta_problems()
        if self.environment == "production" and not _https_origin(self.public_web_origin):
            out.append("PUBLIC_WEB_ORIGIN must be an https:// origin")
        if self.storage_backend != "r2":
            out.append("STORAGE_BACKEND must be r2 (Meta must be able to fetch the media)")
        out += self.r2_problems()
        if not _secret(self.token_encryption_keys).strip() or not (self.token_encryption_active_key or "").strip():
            out.append("TOKEN_ENCRYPTION_KEYS / TOKEN_ENCRYPTION_ACTIVE_KEY are not set")
        if not self.dispatch_enabled:
            out.append("DISPATCH_ENABLED must be true")
        ids = self.live_approved_account_ids
        if not ids:
            out.append("LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS lists no approved destination")
        elif any(not re.fullmatch(r"[0-9]{5,30}", i) for i in ids):
            out.append("LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS must contain numeric Instagram account ids only")
        if self.live_publishing_authorization.strip() != LIVE_AUTHORIZATION_PHRASE:
            out.append(f"LIVE_PUBLISHING_AUTHORIZATION must be exactly '{LIVE_AUTHORIZATION_PHRASE}'")
        return out

    @model_validator(mode="after")
    def _guards(self) -> Settings:
        prod, mode = self.environment == "production", self.instagram_provider_mode
        if "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS must list explicit origins, not '*'.")
        if prod and not self.cookie_secure:
            raise ValueError("COOKIE_SECURE must be true in production.")
        if mode == "simulated" and prod:
            raise ValueError("INSTAGRAM_PROVIDER_MODE=simulated is not allowed when APP_ENV=production.")
        has_live_creds = bool((self.meta_app_id or "").strip()) or bool(_secret(self.meta_app_secret).strip())
        if mode == "simulated" and has_live_creds:
            raise ValueError(
                "Simulated provider mode must not be combined with META_APP_ID / META_APP_SECRET. "
                "Remove the live credentials or switch modes."
            )
        if self.public_web_origin.rstrip("/") not in self.cors_origins:
            raise ValueError("PUBLIC_WEB_ORIGIN must be one of CORS_ORIGINS (the browser-facing web origin).")
        if prod and not _https_origin(self.public_web_origin):
            raise ValueError("PUBLIC_WEB_ORIGIN must be an https:// origin when APP_ENV=production.")
        if self.media_signing_key is not None and self.media_signing_key.get_secret_value() and (
                self.media_signing_key.get_secret_value() == self.session_secret.get_secret_value()):
            raise ValueError("MEDIA_SIGNING_KEY must differ from SESSION_SECRET.")
        if self.dispatch_fault_injection and prod:
            raise ValueError("DISPATCH_FAULT_INJECTION is a test-only hook and is refused when APP_ENV=production.")
        if self.publish_simulation_enabled:
            if prod:
                raise ValueError("PUBLISH_SIMULATION_ENABLED is refused when APP_ENV=production.")
            if mode != "simulated":
                raise ValueError("PUBLISH_SIMULATION_ENABLED requires INSTAGRAM_PROVIDER_MODE=simulated.")
            if self.storage_backend != "local":
                raise ValueError("PUBLISH_SIMULATION_ENABLED requires STORAGE_BACKEND=local (the simulator only "
                                 "fetches from the internal media origin).")
        if prod and self.local_user_password is not None and self.local_user_password.get_secret_value():
            raise ValueError("LOCAL_USER_PASSWORD is a development sample login and is refused when APP_ENV=production. "
                             "Create the first administrator with `flipos create-admin`.")
        if mode == "live":
            problems = self.meta_problems()
            if problems:
                raise ValueError("INSTAGRAM_PROVIDER_MODE=live is not fully configured: " + "; ".join(problems) + ".")
        if self.live_publishing_enabled:
            problems = self.live_publish_problems()
            if problems:
                raise ValueError("LIVE_PUBLISHING_ENABLED=true is refused: " + "; ".join(problems) + ".")
        return self

    def publish_config_problem(self) -> str | None:
        """Why publishing must stay idle (None = it may run). Checked by the API, the sweep, the worker at
        claim and again at the final gate. Off by default, for the simulator and for Instagram alike."""
        if self.instagram_provider_mode == "live":
            return self._live_problem_code()
        if not self.publish_simulation_enabled:
            return "publish_simulation_disabled"
        problem = self.dispatch_config_problem()
        if problem:
            return problem
        if self.environment not in ("development", "test"):
            return "simulation_refused_in_production"
        if self.live_publishing_enabled:
            return "live_publishing_refused"
        if self.instagram_provider_mode != "simulated":
            return "provider_mode_unsupported"
        if self.storage_backend != "local":
            return "storage_backend_unsupported"
        if not self.media_internal_base_url.strip():
            return "media_internal_origin_missing"
        try:
            u = urlsplit(self.media_internal_base_url.strip())
            port = u.port
        except ValueError:
            return "media_internal_origin_invalid"
        if u.scheme not in ("http", "https") or not u.hostname or u.path not in ("", "/") or u.query or port == 0:
            return "media_internal_origin_invalid"
        if not self.sim_internal_url.strip():
            return "simulator_not_configured"
        return None

    def _live_problem_code(self) -> str | None:
        if not self.live_publishing_enabled:
            return "live_publishing_disabled"
        if self.live_publish_problems():
            return "live_config_incomplete"
        return self._dispatch_problem_code()

    def dispatch_config_problem(self) -> str | None:
        """Why the dispatch processes must stay idle (None = they may run). Checked at start and on every
        loop: an invalid configuration idles the process with a visible reason instead of crash-looping.
        Live: nothing is prepared or handed off until real publishing is switched on, so a post can never be
        moved past its schedule by a deployment that could not have published it."""
        if not self.dispatch_enabled:
            return "dispatch_disabled"
        if self.instagram_provider_mode == "disabled":
            return "provider_disabled"
        if self.instagram_provider_mode == "live":
            return self._live_problem_code()
        if self.environment == "production":
            return "simulation_refused_in_production"
        return self._dispatch_problem_code()


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
