"""SQLAlchemy 2 schema for the Phase 1 foundation.

Tenant rule: every tenant-owned table carries ``client_id`` and every cross-table reference between
tenant-owned rows is a COMPOSITE foreign key ``(x_id, client_id)`` so a row can never point at another
tenant's row, even with a direct SQL insert.

Prompt 6 (migration 0006) adds publish_containers, publish_intents, publish_evidence,
publish_quota_observations and publish_quota_reservations, a ``work_key`` on dispatch actions/executions,
the logical-post publish barrier and publish columns on scheduled_posts.
Prompt 5 (migration 0005) adds dispatch_actions, dispatch_outbox, dispatch_executions,
dispatch_deliveries, dispatch_pauses, dispatch_control_events, dispatch_heartbeats and four observed
dispatch columns on scheduled_posts. Prompt 4 (migration 0004) adds schedule/target columns, import_previews,
import_preview_assets, import_batches and import_records.
Prompt 2 (migration 0002) adds: connection columns, connection_credentials, oauth_attempts,
oauth_selection_candidates.
Prompt 3 (migration 0003) adds: verified-asset columns on upload_assets, media_uploads, media_jobs.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .domain.permissions import Role
from .domain.states import RESUME_STEPS, UNSCHEDULED_STATUSES, PostStatus

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _in(col: str, values) -> str:
    return f"{col} IN ({', '.join(repr(str(v)) for v in sorted(values, key=str))})"


UUID_PK = dict(primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()"))
NOW = dict(server_default=func.now())
POST_STATUSES = [s.value for s in PostStatus]
FORMATS = ("FEED_IMAGE", "CAROUSEL", "REEL", "STORY")
NEXT_ACTIONS = ("ENQUEUE", "PREPARE", "CREATE_CONTAINER", "POLL_CONTAINER", "PUBLISH", "RECONCILE", "HANDOFF")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        UniqueConstraint("email", name="uq_users_email"),
        UniqueConstraint("facebook_user_id", name="uq_users_facebook_user_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    auth_issuer: Mapped[str] = mapped_column(String(40), server_default="local-only")  # "facebook": has no password
    facebook_user_id: Mapped[str | None] = mapped_column(String(40))  # specific to our Meta app
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class ClientAccount(Base):
    __tablename__ = "client_accounts"
    __table_args__ = (UniqueConstraint("slug", name="uq_client_accounts_slug"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    slug: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200))
    timezone: Mapped[str] = mapped_column(String(64))  # IANA zone; validated in the app layer
    requires_approval: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "client_id", name="uq_memberships_user_id_client_id"),
        CheckConstraint(_in("role", [r.value for r in Role]), name="role_valid"),
        Index("ix_memberships_client_id", "client_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class WorkspaceInvite(Base):
    """One-time invite, accepted by signing in with Facebook. The link's token is stored only as a digest."""

    __tablename__ = "workspace_invites"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_workspace_invites_token_hash"),
        CheckConstraint(_in("role", [r.value for r in Role]), name="role_valid"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        Index("ix_workspace_invites_client_id", "client_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(20))
    token_hash: Mapped[str] = mapped_column(String(64))
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
        Index("ix_auth_sessions_user_id", "user_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64))  # HMAC-SHA256 of the cookie token
    active_client_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("client_accounts.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


CONNECTION_STATUSES = ("SYNTHETIC", "ACTIVE", "TEMP_UNAVAILABLE", "NEEDS_REAUTH", "DISCONNECTED")
# Statuses that hold the client's single connected identity (one per client, see partial index).
LIVE_CONNECTION_STATUSES = ("ACTIVE", "TEMP_UNAVAILABLE", "NEEDS_REAUTH")
CONNECTION_ENVIRONMENTS = ("local-seed", "simulated", "live")
ATTEMPT_STATUSES = ("PENDING", "EXCHANGING", "AWAITING_SELECTION", "COMPLETED", "CANCELLED", "FAILED",
                    "EXPIRED", "INVALIDATED")
ATTEMPT_OPEN_STATUSES = ("PENDING", "EXCHANGING", "AWAITING_SELECTION")


class InstagramConnection(Base):
    """Target Instagram identity for a client. Provider IDs are opaque strings; ``username`` is a
    display label only and is never used to route a post.

    ``environment`` separates identity namespaces: ``local-seed`` (Prompt 1 placeholder rows, status
    SYNTHETIC), ``simulated`` (IDs prefixed ``sim:``) and ``live``. A DB trigger forbids changing
    client, environment, provider or provider IDs, so a simulated row can never be promoted to live.
    ``generation`` increases on every credential change and on disconnect; writers that read an older
    generation are rejected. Tokens are NOT here: see ``connection_credentials``.
    """

    __tablename__ = "instagram_connections"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_instagram_connections_id_client_id"),
        UniqueConstraint(
            "client_id", "provider_account_id", name="uq_instagram_connections_client_id_provider"
        ),
        CheckConstraint(_in("status", CONNECTION_STATUSES), name="status_valid"),
        CheckConstraint(_in("environment", CONNECTION_ENVIRONMENTS), name="environment_valid"),
        CheckConstraint("(status = 'SYNTHETIC') = (environment = 'local-seed')", name="seed_rows_are_synthetic"),
        CheckConstraint(
            "(environment = 'simulated') = (left(provider_account_id, 4) = 'sim:')", name="identity_namespace"
        ),
        CheckConstraint(
            "account_type IS NULL OR " + _in("account_type", ["BUSINESS", "CREATOR", "PROFESSIONAL"]), name="account_type_valid"
        ),
        CheckConstraint("generation >= 1 AND health_failures >= 0", name="counters_valid"),
        Index(
            "uq_instagram_connections_one_live_per_client",
            "client_id",
            unique=True,
            postgresql_where=text("status IN ('ACTIVE', 'NEEDS_REAUTH', 'TEMP_UNAVAILABLE')"),
        ),
        Index("ix_instagram_connections_provider_user", "provider_user_id",
              postgresql_where=text("provider_user_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    provider_account_id: Mapped[str] = mapped_column(Text)
    display_username: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    # --- Prompt 2 ---
    provider: Mapped[str] = mapped_column(String(40), server_default="local-placeholder")
    environment: Mapped[str] = mapped_column(String(20), server_default="local-seed")
    provider_user_id: Mapped[str | None] = mapped_column(Text)  # who authorized (opaque, namespaced)
    page_id: Mapped[str | None] = mapped_column(Text)            # linked Page (opaque), when applicable
    page_name: Mapped[str | None] = mapped_column(Text)
    account_type: Mapped[str | None] = mapped_column(String(20))
    granted_scopes: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    capabilities: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    token_class: Mapped[str | None] = mapped_column(String(20))
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NULL = unknown
    data_access_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NULL = unknown
    generation: Mapped[int] = mapped_column(Integer, server_default="1")
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connected_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disconnect_reason: Mapped[str | None] = mapped_column(String(40))
    last_health_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_health_status: Mapped[str | None] = mapped_column(String(30))
    health_failures: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class ConnectionCredential(Base):
    """Encrypted provider token for one connection (AES-256-GCM envelope, key id outside the DB).
    Never selected by API read paths; deleted on disconnect, confirmed revocation or replacement."""

    __tablename__ = "connection_credentials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["connection_id", "client_id"],
            ["instagram_connections.id", "instagram_connections.client_id"],
            name="fk_connection_credentials_connection",
            ondelete="CASCADE",
        ),
        UniqueConstraint("connection_id", "token_kind", name="uq_connection_credentials_connection_kind"),
        CheckConstraint(_in("token_kind", ["user", "page"]), name="token_kind_valid"),
        CheckConstraint("left(ciphertext, 3) = 'v1.'", name="ciphertext_is_envelope"),
        Index("ix_connection_credentials_key_id", "key_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    connection_generation: Mapped[int] = mapped_column(Integer)
    token_kind: Mapped[str] = mapped_column(String(10))
    key_id: Mapped[str] = mapped_column(String(40))
    ciphertext: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class OAuthAttempt(Base):
    """One authorization round trip. ``state`` is stored only as a SHA-256 digest and is bound to
    the session, actor, client and provider. Temporary secrets (PKCE verifier, candidate token) are
    encrypted and MUST be NULL once the attempt is no longer open (DB CHECK)."""

    __tablename__ = "oauth_attempts"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_oauth_attempts_id_client_id"),
        UniqueConstraint("state_digest", name="uq_oauth_attempts_state_digest"),
        ForeignKeyConstraint(
            ["replaces_connection_id", "client_id"],
            ["instagram_connections.id", "instagram_connections.client_id"],
            name="fk_oauth_attempts_replaces_connection",
        ),
        CheckConstraint(_in("status", ATTEMPT_STATUSES), name="status_valid"),
        CheckConstraint(_in("environment", ["simulated", "live"]), name="environment_valid"),
        CheckConstraint(
            _in("status", ATTEMPT_OPEN_STATUSES) + " OR (pkce_verifier_ct IS NULL AND candidate_token_ct IS NULL)",
            name="closed_attempt_has_no_secrets",
        ),
        Index("ix_oauth_attempts_client_status", "client_id", "status"),
        Index("ix_oauth_attempts_session", "session_id"),
        Index("ix_oauth_attempts_open_expiry", "expires_at",
              postgresql_where=text("status IN ('PENDING', 'EXCHANGING', 'AWAITING_SELECTION')")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("auth_sessions.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(40))
    environment: Mapped[str] = mapped_column(String(20))
    state_digest: Mapped[str] = mapped_column(String(64))
    pkce_verifier_ct: Mapped[str | None] = mapped_column(Text)
    candidate_token_ct: Mapped[str | None] = mapped_column(Text)
    return_path: Mapped[str] = mapped_column(String(200))
    replaces_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(24), server_default="PENDING")
    failure_code: Mapped[str | None] = mapped_column(String(40))
    missing_scopes: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    granted_scopes: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    provider_user_id: Mapped[str | None] = mapped_column(Text)
    token_class: Mapped[str | None] = mapped_column(String(20))
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    data_access_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    skipped_incomplete: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    selection_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OAuthSelectionCandidate(Base):
    """A linked identity offered to the operator. The browser only ever sees an opaque handle; its
    SHA-256 digest is stored here and is only valid through the owning attempt (same session, actor,
    client) until ``oauth_attempts.selection_expires_at``. Rows are deleted when the attempt closes."""

    __tablename__ = "oauth_selection_candidates"
    __table_args__ = (
        ForeignKeyConstraint(
            ["attempt_id", "client_id"],
            ["oauth_attempts.id", "oauth_attempts.client_id"],
            name="fk_oauth_selection_candidates_attempt",
            ondelete="CASCADE",
        ),
        UniqueConstraint("handle_digest", name="uq_oauth_selection_candidates_handle_digest"),
        UniqueConstraint("attempt_id", "position", name="uq_oauth_selection_candidates_attempt_position"),
        Index("uq_oauth_selection_candidates_attempt_account", "attempt_id", "provider_account_id", unique=True,
              postgresql_where=text("provider_account_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    attempt_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    position: Mapped[int] = mapped_column(SmallInteger)
    handle_digest: Mapped[str] = mapped_column(String(64))
    provider_account_id: Mapped[str | None] = mapped_column(Text)
    username: Mapped[str | None] = mapped_column(Text)
    account_type: Mapped[str | None] = mapped_column(String(20))
    page_id: Mapped[str | None] = mapped_column(Text)
    page_name: Mapped[str | None] = mapped_column(Text)
    eligible: Mapped[bool] = mapped_column(Boolean)
    ineligible_reason: Mapped[str | None] = mapped_column(String(60))
    capabilities: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    page_token_ct: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


ASSET_STATUSES = ("READY", "PURGED")
UPLOAD_STATUSES = ("ISSUED", "RECEIVED", "VERIFYING", "READY", "REJECTED", "FAILED", "EXPIRED", "CANCELLED")
UPLOAD_OPEN_STATUSES = ("ISSUED", "RECEIVED", "VERIFYING")
UPLOAD_PURPOSES = ("FEED_IMAGE", "CAROUSEL", "REEL", "STORY", "AUDIO")
JOB_STATUSES = ("QUEUED", "RUNNING", "DONE", "FAILED")


class UploadAsset(Base):
    """A VERIFIED asset: immutable, server-controlled bytes (Prompt 3). Rows are created only by the
    media worker from one upload's snapshot. ``storage_key`` is internal and never returned by the API.
    Bytes may later be purged by retention cleanup; the row then stays as a tombstone (status PURGED)
    because immutable revisions keep referencing it."""

    __tablename__ = "upload_assets"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_upload_assets_id_client_id"),
        UniqueConstraint("client_id", "storage_key", name="uq_upload_assets_client_id_storage_key"),
        UniqueConstraint("upload_id", name="uq_upload_assets_upload_id"),  # one upload -> at most one asset
        ForeignKeyConstraint(
            ["upload_id", "client_id"], ["media_uploads.id", "media_uploads.client_id"],
            name="fk_upload_assets_upload",
        ),
        CheckConstraint(_in("kind", ["AUDIO", "IMAGE", "VIDEO"]), name="kind_valid"),
        CheckConstraint("byte_size > 0", name="byte_size_positive"),
        CheckConstraint("char_length(sha256) = 64", name="sha256_len"),
        CheckConstraint(_in("status", ASSET_STATUSES), name="status_valid"),
        CheckConstraint("(status = 'PURGED') = (purged_at IS NOT NULL)", name="purge_consistent"),
        CheckConstraint("(width IS NULL) = (height IS NULL) AND (width IS NULL OR (width > 0 AND height > 0))",
                        name="dimensions_valid"),
        CheckConstraint("rotation IS NULL OR rotation IN (0, 90, 180, 270)", name="rotation_valid"),
        CheckConstraint("duration_ms IS NULL OR duration_ms > 0", name="duration_positive"),
        Index("ix_upload_assets_client_created", "client_id", text("created_at DESC")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(10))
    content_type: Mapped[str] = mapped_column(String(100))
    byte_size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    # --- Prompt 3 (all nullable so that pre-0003 rows stay valid) ---
    upload_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(10), server_default="READY")
    display_filename: Mapped[str | None] = mapped_column(String(255))  # untrusted label, never identity
    width: Mapped[int | None] = mapped_column(Integer)    # normalized (display orientation applied)
    height: Mapped[int | None] = mapped_column(Integer)
    rotation: Mapped[int | None] = mapped_column(SmallInteger)  # degrees clockwise to display upright
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    container: Mapped[str | None] = mapped_column(String(40))
    video_codec: Mapped[str | None] = mapped_column(String(40))
    audio_codec: Mapped[str | None] = mapped_column(String(40))
    frame_rate_milli: Mapped[int | None] = mapped_column(Integer)  # frames per 1000 s (30 fps = 30000)
    bit_rate: Mapped[int | None] = mapped_column(BigInteger)  # bits per second, as probed
    profile_version: Mapped[str | None] = mapped_column(String(40))
    validator_version: Mapped[str | None] = mapped_column(String(40))
    converted_from: Mapped[str | None] = mapped_column(String(100))  # e.g. image/png (explicit conversion)
    source_sha256: Mapped[str | None] = mapped_column(String(64))  # digest of the uploaded snapshot
    notes: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))  # safe, fixed strings
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MediaUpload(Base):
    """One upload ATTEMPT, scoped to a client and the actor who requested it. Lifecycle:
    ISSUED -> RECEIVED (snapshot captured) -> VERIFYING -> READY | REJECTED | FAILED, or EXPIRED/CANCELLED.
    Kept separate from the post state machine. ``staging_key``/``snapshot_key`` are server-generated
    and internal. ``reserved_bytes`` counts against the client quota until ``quota_released_at`` is set
    (exactly once, guarded by ``WHERE quota_released_at IS NULL``)."""

    __tablename__ = "media_uploads"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_media_uploads_id_client_id"),
        UniqueConstraint("staging_key", name="uq_media_uploads_staging_key"),
        UniqueConstraint("snapshot_key", name="uq_media_uploads_snapshot_key"),
        UniqueConstraint("asset_id", name="uq_media_uploads_asset_id"),
        ForeignKeyConstraint(
            ["asset_id", "client_id"], ["upload_assets.id", "upload_assets.client_id"],
            name="fk_media_uploads_asset", use_alter=True,
        ),
        ForeignKeyConstraint(
            ["replaces_upload_id", "client_id"], ["media_uploads.id", "media_uploads.client_id"],
            name="fk_media_uploads_replaces",
        ),
        CheckConstraint(_in("status", UPLOAD_STATUSES), name="status_valid"),
        CheckConstraint(_in("purpose", UPLOAD_PURPOSES), name="purpose_valid"),
        CheckConstraint("declared_size > 0 AND reserved_bytes >= 0 AND generation >= 1", name="counters_valid"),
        CheckConstraint("(status = 'READY') = (asset_id IS NOT NULL)", name="ready_has_asset"),
        CheckConstraint(
            "status NOT IN ('RECEIVED', 'VERIFYING', 'READY') OR snapshot_key IS NOT NULL",
            name="received_has_snapshot",
        ),
        CheckConstraint(
            _in("status", UPLOAD_OPEN_STATUSES) + " OR quota_released_at IS NOT NULL", name="closed_releases_quota"
        ),
        Index("ix_media_uploads_client_open", "client_id",
              postgresql_where=text("status IN ('ISSUED', 'RECEIVED', 'VERIFYING')")),
        Index("ix_media_uploads_expiry", "expires_at", postgresql_where=text("status = 'ISSUED'")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    purpose: Mapped[str] = mapped_column(String(16))
    declared_content_type: Mapped[str] = mapped_column(String(100))
    declared_size: Mapped[int] = mapped_column(BigInteger)
    display_filename: Mapped[str | None] = mapped_column(String(255))
    staging_key: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), server_default="ISSUED")
    error_code: Mapped[str | None] = mapped_column(String(48))
    generation: Mapped[int] = mapped_column(Integer, server_default="1")
    replaces_upload_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshot_key: Mapped[str | None] = mapped_column(Text)
    snapshot_size: Mapped[int | None] = mapped_column(BigInteger)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reserved_bytes: Mapped[int] = mapped_column(BigInteger)
    quota_released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MediaJob(Base):
    """Durable verification work (database-backed queue; Redis stays deferred to Prompt 5). A worker
    claims a job with a short transaction (``FOR UPDATE SKIP LOCKED``), gets a fresh ``lease_token`` and
    an expiring lease, and works WITHOUT holding locks. Every write-back is conditional on the token, so
    a stale worker whose lease was reclaimed cannot overwrite the newer result."""

    __tablename__ = "media_jobs"
    __table_args__ = (
        UniqueConstraint("upload_id", "kind", name="uq_media_jobs_upload_kind"),  # queued at most once
        ForeignKeyConstraint(
            ["upload_id", "client_id"], ["media_uploads.id", "media_uploads.client_id"],
            name="fk_media_jobs_upload", ondelete="CASCADE",
        ),
        CheckConstraint(_in("status", JOB_STATUSES), name="status_valid"),
        CheckConstraint(_in("kind", ["verify"]), name="kind_valid"),
        CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="attempts_valid"),
        CheckConstraint("status <> 'RUNNING' OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
                        name="running_has_lease"),
        Index("ix_media_jobs_ready", "run_after", postgresql_where=text("status = 'QUEUED'")),
        Index("ix_media_jobs_lease", "lease_expires_at", postgresql_where=text("status = 'RUNNING'")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    upload_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(16), server_default="verify")
    status: Mapped[str] = mapped_column(String(10), server_default="QUEUED")
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, server_default="3")
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ScheduledPost(Base):
    __tablename__ = "scheduled_posts"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_scheduled_posts_id_client_id"),
        ForeignKeyConstraint(
            ["target_connection_id", "client_id"],
            ["instagram_connections.id", "instagram_connections.client_id"],
            name="fk_scheduled_posts_target_connection",
        ),
        CheckConstraint(_in("status", POST_STATUSES), name="status_valid"),
        CheckConstraint("format IS NULL OR " + _in("format", FORMATS), name="format_valid"),
        CheckConstraint(
            "next_action IS NULL OR " + _in("next_action", NEXT_ACTIONS), name="next_action_valid"
        ),
        CheckConstraint(
            "resume_step IS NULL OR " + _in("resume_step", RESUME_STEPS), name="resume_step_valid"
        ),
        CheckConstraint("status <> 'RETRY_WAIT' OR resume_step IS NOT NULL", name="retry_has_resume"),
        CheckConstraint("current_revision_no >= 1", name="revision_positive"),
        CheckConstraint("attempt_count >= 0", name="attempt_count_nonneg"),
        CheckConstraint("version >= 1 AND generation >= 1", name="counters_positive"),
        # A post may only leave the unscheduled statuses once it has a target identity and a time.
        CheckConstraint(
            _in("status", UNSCHEDULED_STATUSES)
            + " OR (scheduled_at IS NOT NULL AND target_connection_id IS NOT NULL)",
            name="scheduled_needs_target_and_time",
        ),
        CheckConstraint(
            "status <> 'PUBLISHED' OR (provider_media_id IS NOT NULL AND published_at IS NOT NULL)",
            name="published_needs_evidence",
        ),
        # --- Prompt 6 (migration 0006): the logical-post publish barrier and evidence-backed outcomes ---
        CheckConstraint(
            "status NOT IN ('PUBLISHING', 'UNKNOWN_PUBLISH', 'PUBLISHED_ID_PENDING') OR publish_barrier_at IS NOT NULL",
            name="uncertain_needs_barrier",
        ),
        CheckConstraint(
            "publish_barrier_at IS NULL OR status IN ('PUBLISHING', 'UNKNOWN_PUBLISH', 'PUBLISHED_ID_PENDING', "
            "'PUBLISHED')", name="barrier_holds_post_intent_status",
        ),
        CheckConstraint(
            "status <> 'PUBLISHED_ID_PENDING' OR (publish_evidence_id IS NOT NULL AND publish_confirmed_at IS NOT NULL"
            " AND provider_media_id IS NULL)", name="id_pending_needs_evidence",
        ),
        CheckConstraint("status <> 'PUBLISHED' OR publish_barrier_at IS NULL OR publish_evidence_id IS NOT NULL",
                        name="published_has_evidence_row"),
        CheckConstraint("publish_mode IS NULL OR publish_mode IN ('live', 'simulated')", name="publish_mode_valid"),
        CheckConstraint("(publish_mode IS NULL) = (publish_generation IS NULL)", name="publish_mode_bound"),
        Index(
            "uq_scheduled_posts_media_per_destination",
            "target_environment",
            "target_account_id",
            "provider_media_id",
            unique=True,
            postgresql_where=text("provider_media_id IS NOT NULL"),
        ),
        Index("ix_scheduled_posts_publish_next", "publish_next_at",
              postgresql_where=text("publish_next_at IS NOT NULL")),
        CheckConstraint(
            "approved_revision_no IS NULL OR approved_revision_no <= current_revision_no",
            name="approved_revision_known",
        ),
        Index(
            "uq_scheduled_posts_known_provider_media",
            "client_id",
            "target_connection_id",
            "provider_media_id",
            unique=True,
            postgresql_where=text("provider_media_id IS NOT NULL"),
        ),
        Index(
            "ix_scheduled_posts_due",
            "scheduled_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_scheduled_posts_next_action",
            "next_action_at",
            postgresql_where=text("next_action IS NOT NULL"),
        ),
        Index(
            "ix_scheduled_posts_calendar",
            "client_id",
            "scheduled_at",
            postgresql_where=text("scheduled_at IS NOT NULL"),
        ),
        Index("ix_scheduled_posts_client_created", "client_id", text("created_at DESC"), "id"),
        Index(
            "ix_scheduled_posts_lease",
            "lease_expires_at",
            postgresql_where=text("lease_owner IS NOT NULL"),
        ),
        # --- Prompt 4 (migration 0004) ---
        ForeignKeyConstraint(
            ["import_batch_id", "client_id"], ["import_batches.id", "import_batches.client_id"],
            name="fk_scheduled_posts_import_batch",
        ),
        CheckConstraint(
            "(target_environment IS NULL AND target_account_id IS NULL AND target_connection_generation IS NULL)"
            " OR (target_connection_id IS NOT NULL AND target_environment IN ('simulated', 'live')"
            " AND target_account_id IS NOT NULL AND target_connection_generation >= 1)",
            name="target_identity_complete",
        ),
        CheckConstraint("external_id IS NULL OR target_account_id IS NOT NULL", name="external_id_has_target"),
        CheckConstraint(
            "approved_generation IS NULL OR approved_revision_no IS NOT NULL", name="approval_binds_revision"
        ),
        Index(
            "uq_scheduled_posts_external_id",
            "client_id",
            "target_environment",
            "target_account_id",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(24), server_default="DRAFT")
    format: Mapped[str | None] = mapped_column(String(16))
    target_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # content versioning
    current_revision_no: Mapped[int] = mapped_column(Integer, server_default="1")
    approved_revision_no: Mapped[int | None] = mapped_column(Integer)
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generation: Mapped[int] = mapped_column(Integer, server_default="1")  # bumps on reschedule
    version: Mapped[int] = mapped_column(Integer, server_default="1")  # optimistic row version
    # schedule (denormalised copy of the current revision, for due/calendar indexes)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # worker state (written by later phases)
    next_action: Mapped[str | None] = mapped_column(String(20))
    next_action_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resume_step: Mapped[str | None] = mapped_column(String(20))
    attempt_count: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    lease_owner: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # provider state, kept apart from the application status above (opaque strings)
    provider_container_id: Mapped[str | None] = mapped_column(Text)
    provider_container_state: Mapped[str | None] = mapped_column(Text)
    provider_media_id: Mapped[str | None] = mapped_column(Text)
    permalink: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # actual evidence
    failure_category: Mapped[str | None] = mapped_column(String(40))
    failure_message: Mapped[str | None] = mapped_column(Text)  # safe text only, never provider bodies
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # --- Prompt 4: the exact scheduled revision, destination identity and import provenance ---
    scheduled_revision_no: Mapped[int | None] = mapped_column(Integer)
    target_environment: Mapped[str | None] = mapped_column(String(20))       # simulated | live
    target_account_id: Mapped[str | None] = mapped_column(Text)              # opaque provider identity
    target_connection_generation: Mapped[int | None] = mapped_column(Integer)  # connection generation bound
    approved_generation: Mapped[int | None] = mapped_column(Integer)         # schedule generation approved
    external_id: Mapped[str | None] = mapped_column(String(100))             # operator's id from an import
    import_batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    import_content_hash: Mapped[str | None] = mapped_column(String(64))      # canonical row as imported
    imported_revision_no: Mapped[int | None] = mapped_column(Integer)        # revision the import created
    # --- Prompt 5: observed dispatch facts (database time) and the safe reason code of the last stop ---
    dispatch_reason: Mapped[str | None] = mapped_column(String(48))   # e.g. missed_deadline, paused_client
    prepared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handed_off_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # --- Prompt 6: simulated publishing (see dispatch/publisher.py) ---
    publish_mode: Mapped[str | None] = mapped_column(String(12))          # 'simulated' = authorized
    publish_generation: Mapped[int | None] = mapped_column(Integer)       # schedule generation authorized
    publish_stage: Mapped[str | None] = mapped_column(String(32))         # safe provider stage label
    publish_reason: Mapped[str | None] = mapped_column(String(48))        # safe code of the last hold
    publish_next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # durable next step
    publish_barrier_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # intent committed
    publish_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # local observation
    provider_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # provider's time
    publish_evidence_id: Mapped[int | None] = mapped_column(BigInteger)
    reconcile_reads: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    reconcile_budget: Mapped[int] = mapped_column(SmallInteger, server_default="0")


class PostRevision(Base):
    """Immutable content snapshot (DB trigger blocks UPDATE/DELETE). Approval binds to one of these."""

    __tablename__ = "post_revisions"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_post_revisions_id_client_id"),
        UniqueConstraint("post_id", "revision_no", name="uq_post_revisions_post_id_revision_no"),
        ForeignKeyConstraint(
            ["post_id", "client_id"],
            ["scheduled_posts.id", "scheduled_posts.client_id"],
            name="fk_post_revisions_post",
        ),
        ForeignKeyConstraint(
            ["target_connection_id", "client_id"],
            ["instagram_connections.id", "instagram_connections.client_id"],
            name="fk_post_revisions_target_connection",
        ),
        CheckConstraint("revision_no >= 1", name="revision_positive"),
        CheckConstraint("format IS NULL OR " + _in("format", FORMATS), name="format_valid"),
        CheckConstraint(
            "(tz_name IS NULL AND scheduled_at IS NULL AND local_wall_time IS NULL "
            "AND utc_offset_minutes IS NULL) OR (tz_name IS NOT NULL AND scheduled_at IS NOT NULL "
            "AND local_wall_time IS NOT NULL AND utc_offset_minutes IS NOT NULL)",
            name="schedule_all_or_none",
        ),
        CheckConstraint(
            "(target_environment IS NULL AND target_account_id IS NULL AND target_connection_generation IS NULL)"
            " OR (target_connection_id IS NOT NULL AND target_environment IN ('simulated', 'live')"
            " AND target_account_id IS NOT NULL AND target_connection_generation >= 1)",
            name="target_identity_complete",
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    revision_no: Mapped[int] = mapped_column(Integer)
    composed_text: Mapped[str] = mapped_column(Text)  # final caption text
    format: Mapped[str | None] = mapped_column(String(16))
    target_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # UTC instant
    tz_name: Mapped[str | None] = mapped_column(String(64))  # original IANA zone
    local_wall_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))  # as entered
    utc_offset_minutes: Mapped[int | None] = mapped_column(SmallInteger)  # resolved offset
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    # --- Prompt 4: destination identity and validation version, frozen with the content ---
    target_environment: Mapped[str | None] = mapped_column(String(20))
    target_account_id: Mapped[str | None] = mapped_column(Text)
    target_connection_generation: Mapped[int | None] = mapped_column(Integer)
    profile_version: Mapped[str | None] = mapped_column(String(40))
    # The exact audio choice (services/audio.py): NULL = the media's own sound. Immutable with the revision.
    audio: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class PostMediaItem(Base):
    """Ordered, immutable asset reference within one revision."""

    __tablename__ = "post_media_items"
    __table_args__ = (
        UniqueConstraint("revision_id", "position", name="uq_post_media_items_revision_position"),
        ForeignKeyConstraint(
            ["revision_id", "client_id"],
            ["post_revisions.id", "post_revisions.client_id"],
            name="fk_post_media_items_revision",
        ),
        ForeignKeyConstraint(
            ["asset_id", "client_id"],
            ["upload_assets.id", "upload_assets.client_id"],
            name="fk_post_media_items_asset",
        ),
        CheckConstraint("position >= 1", name="position_positive"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    revision_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    asset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    position: Mapped[int] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class PublishAuditLog(Base):
    """Append-only (DB trigger blocks UPDATE/DELETE). ``details`` holds safe, non-secret fields only."""

    __tablename__ = "publish_audit_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["post_id", "client_id"],
            ["scheduled_posts.id", "scheduled_posts.client_id"],
            name="fk_publish_audit_logs_post",
        ),
        CheckConstraint(_in("actor_type", ["USER", "SYSTEM"]), name="actor_type_valid"),
        Index("ix_publish_audit_logs_client_created", "client_id", text("created_at DESC"), "id"),
        Index("ix_publish_audit_logs_post", "post_id", "id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id"))
    post_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    actor_type: Mapped[str] = mapped_column(String(10))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    event_type: Mapped[str] = mapped_column(String(60))
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[str | None] = mapped_column(String(24))
    revision_no: Mapped[int | None] = mapped_column(Integer)
    request_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class IdempotencyReceipt(Base):
    """Binds (tenant, target, operation, key) to a canonical payload hash and the stored response.
    Written in the SAME transaction as the effect, so one effect exists per key."""

    __tablename__ = "idempotency_receipts"
    __table_args__ = (
        UniqueConstraint(
            "client_id", "target", "operation", "key", name="uq_idempotency_receipts_scope"
        ),
        CheckConstraint("char_length(key) BETWEEN 1 AND 128", name="key_length"),
        Index("ix_idempotency_receipts_expires_at", "expires_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    target: Mapped[str] = mapped_column(String(80))
    operation: Mapped[str] = mapped_column(String(60))
    key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(SmallInteger)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    resource_type: Mapped[str | None] = mapped_column(String(40))
    resource_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# --------------------------------------------------------------------------------------------------
# Prompt 4 (migration 0004): monthly import. A preview is short-lived review data and creates no
# posts; a batch is the durable receipt of one commit; records are its per-row outcomes. Batches and
# records are append-only (same trigger as revisions and audit).
# --------------------------------------------------------------------------------------------------
PREVIEW_STATUSES = ("OPEN", "COMMITTED", "EXPIRED", "SUPERSEDED")
IMPORT_OUTCOMES = ("CREATED", "UNCHANGED", "KEPT_CANCELLED", "KEPT_EDITED")


class ImportPreview(Base):
    """Server-side review snapshot, bound to actor, client, destination (environment, opaque account,
    connection generation), approval policy, validation versions and every row's canonical content,
    ordered asset ids + digests and resolved times. Commit applies exactly this snapshot or nothing."""

    __tablename__ = "import_previews"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_import_previews_id_client_id"),
        ForeignKeyConstraint(
            ["target_connection_id", "client_id"],
            ["instagram_connections.id", "instagram_connections.client_id"],
            name="fk_import_previews_target_connection",
        ),
        CheckConstraint(_in("status", PREVIEW_STATUSES), name="status_valid"),
        CheckConstraint("target_environment IN ('simulated', 'live')", name="target_environment_valid"),
        CheckConstraint("row_count >= 0 AND valid_count >= 0 AND error_count >= 0 AND warning_count >= 0",
                        name="counts_valid"),
        Index("ix_import_previews_client_created", "client_id", text("created_at DESC")),
        Index("ix_import_previews_open_expiry", "expires_at", postgresql_where=text("status = 'OPEN'")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(12), server_default="OPEN")
    file_name: Mapped[str | None] = mapped_column(String(255))   # untrusted label
    file_sha256: Mapped[str] = mapped_column(String(64))
    file_bytes: Mapped[int] = mapped_column(Integer)
    selection: Mapped[list | None] = mapped_column(JSONB)          # NULL = whole file; else external ids
    content_hash: Mapped[str] = mapped_column(String(64))          # canonical hash of the reviewed rows
    row_count: Mapped[int] = mapped_column(Integer)
    valid_count: Mapped[int] = mapped_column(Integer)
    error_count: Mapped[int] = mapped_column(Integer)
    warning_count: Mapped[int] = mapped_column(Integer)
    can_commit: Mapped[bool] = mapped_column(Boolean)
    target_connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    target_environment: Mapped[str] = mapped_column(String(20))
    target_account_id: Mapped[str] = mapped_column(Text)
    target_connection_generation: Mapped[int] = mapped_column(Integer)
    target_handle: Mapped[str | None] = mapped_column(Text)       # display only
    requires_approval: Mapped[bool] = mapped_column(Boolean)
    actor_role: Mapped[str] = mapped_column(String(20))
    versions: Mapped[dict] = mapped_column(JSONB)                 # profile, validator, rules versions
    rows: Mapped[list] = mapped_column(JSONB)                     # canonical per-row review data
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    committed_batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ImportPreviewAsset(Base):
    """Assets a still-open preview relies on: cleanup will not purge them during the review window."""

    __tablename__ = "import_preview_assets"
    __table_args__ = (
        ForeignKeyConstraint(["preview_id", "client_id"], ["import_previews.id", "import_previews.client_id"],
                             name="fk_import_preview_assets_preview", ondelete="CASCADE"),
        ForeignKeyConstraint(["asset_id", "client_id"], ["upload_assets.id", "upload_assets.client_id"],
                             name="fk_import_preview_assets_asset"),
        CheckConstraint("char_length(sha256) = 64", name="sha256_len"),
        Index("ix_import_preview_assets_asset", "asset_id"),
    )
    preview_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    sha256: Mapped[str] = mapped_column(String(64))


class ImportBatch(Base):
    """Durable receipt of one committed import, written in the same transaction as its posts."""

    __tablename__ = "import_batches"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_import_batches_id_client_id"),
        UniqueConstraint("client_id", "idempotency_key", name="uq_import_batches_client_id_idempotency_key"),
        ForeignKeyConstraint(["preview_id", "client_id"], ["import_previews.id", "import_previews.client_id"],
                             name="fk_import_batches_preview"),
        ForeignKeyConstraint(
            ["target_connection_id", "client_id"],
            ["instagram_connections.id", "instagram_connections.client_id"],
            name="fk_import_batches_target_connection",
        ),
        CheckConstraint("row_count = created_count + unchanged_count + kept_count", name="counts_add_up"),
        Index("ix_import_batches_client_committed", "client_id", text("committed_at DESC")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    preview_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    file_name: Mapped[str | None] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64))
    target_connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    target_environment: Mapped[str] = mapped_column(String(20))
    target_account_id: Mapped[str] = mapped_column(Text)
    target_connection_generation: Mapped[int] = mapped_column(Integer)
    requires_approval: Mapped[bool] = mapped_column(Boolean)
    row_count: Mapped[int] = mapped_column(Integer)
    created_count: Mapped[int] = mapped_column(Integer)
    unchanged_count: Mapped[int] = mapped_column(Integer)
    kept_count: Mapped[int] = mapped_column(Integer)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class ImportRecord(Base):
    """One row's outcome in one batch (append-only)."""

    __tablename__ = "import_records"
    __table_args__ = (
        UniqueConstraint("batch_id", "row_no", name="uq_import_records_batch_id_row_no"),
        ForeignKeyConstraint(["batch_id", "client_id"], ["import_batches.id", "import_batches.client_id"],
                             name="fk_import_records_batch"),
        ForeignKeyConstraint(["post_id", "client_id"], ["scheduled_posts.id", "scheduled_posts.client_id"],
                             name="fk_import_records_post"),
        CheckConstraint(_in("outcome", IMPORT_OUTCOMES), name="outcome_valid"),
        CheckConstraint("row_no >= 1", name="row_positive"),
        Index("ix_import_records_post", "post_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    batch_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    row_no: Mapped[int] = mapped_column(Integer)
    external_id: Mapped[str] = mapped_column(String(100))
    outcome: Mapped[str] = mapped_column(String(16))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    revision_no: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


# --------------------------------------------------------------------------------------------------
# Prompt 5 (migration 0005): durable local dispatch. PostgreSQL owns every decision: what is due, which
# revision/generation an action is for, who holds it (lease + fence), whether it finished. Redis only
# carries opaque wake-up messages (action id + delivery sequence) that may be lost or duplicated.
# --------------------------------------------------------------------------------------------------
LOCAL_STEPS = ("PREPARE", "HANDOFF")
# Prompt 6 provider steps. Each has a non-empty work_key (exact child ordinal, container build, poll or
# read sequence); Phase 5 steps keep work_key '' so their identities are unchanged.
PROVIDER_STEPS = ("CREATE_CONTAINER", "POLL_CONTAINER", "PUBLISH", "RECONCILE")
DISPATCH_STEPS = LOCAL_STEPS + PROVIDER_STEPS
_WORK_KEY_CHECK = ("(step IN ('PREPARE', 'HANDOFF')) = (work_key = '') AND "
                   "work_key ~ '^[a-z0-9.]{0,64}$'")
ACTION_STATUSES = ("QUEUED", "CLAIMED", "RETRY_WAIT", "SUCCEEDED", "SUPERSEDED", "FAILED", "EXHAUSTED")
ACTION_OPEN_STATUSES = ("QUEUED", "CLAIMED", "RETRY_WAIT")
OUTBOX_STATUSES = ("PENDING", "LEASED", "SENT", "ABANDONED")
PAUSE_SCOPES = ("GLOBAL", "CLIENT", "ACCOUNT")


class DispatchAction(Base):
    """One LOGICAL step for one exact (post, revision, schedule generation): at most one per step, ever
    (unique). Deliveries (``delivery_seq``) and claims (``fence``) only move forward. Every write by a
    worker is conditional on ``status = 'CLAIMED' AND fence = <its fence>``, so a stale worker that
    resumes after its lease moved on cannot overwrite the newer attempt."""

    __tablename__ = "dispatch_actions"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_dispatch_actions_id_client_id"),
        UniqueConstraint("post_id", "revision_no", "schedule_generation", "step", "work_key",
                         name="uq_dispatch_actions_logical"),
        CheckConstraint(_WORK_KEY_CHECK, name="work_key_valid"),
        ForeignKeyConstraint(["post_id", "client_id"], ["scheduled_posts.id", "scheduled_posts.client_id"],
                             name="fk_dispatch_actions_post"),
        ForeignKeyConstraint(["post_id", "revision_no"], ["post_revisions.post_id", "post_revisions.revision_no"],
                             name="fk_dispatch_actions_revision"),
        CheckConstraint(_in("step", DISPATCH_STEPS), name="step_valid"),
        CheckConstraint(_in("status", ACTION_STATUSES), name="status_valid"),
        CheckConstraint("delivery_seq >= 0 AND fence >= 0 AND attempts >= 0 AND deliveries >= 0",
                        name="counters_valid"),
        CheckConstraint("status <> 'CLAIMED' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)",
                        name="claimed_has_lease"),
        CheckConstraint("status <> 'RETRY_WAIT' OR next_attempt_at IS NOT NULL", name="retry_has_time"),
        Index("ix_dispatch_actions_retry_due", "next_attempt_at", postgresql_where=text("status = 'RETRY_WAIT'")),
        Index("ix_dispatch_actions_claim_expiry", "lease_expires_at", postgresql_where=text("status = 'CLAIMED'")),
        Index("ix_dispatch_actions_open_by_client", "client_id", "status",
              postgresql_where=text("status IN ('QUEUED', 'CLAIMED', 'RETRY_WAIT')")),
        Index("ix_dispatch_actions_post", "post_id", "schedule_generation"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    revision_no: Mapped[int] = mapped_column(Integer)
    schedule_generation: Mapped[int] = mapped_column(Integer)
    connection_generation: Mapped[int] = mapped_column(Integer)
    step: Mapped[str] = mapped_column(String(20))
    work_key: Mapped[str] = mapped_column(String(64), server_default="")
    status: Mapped[str] = mapped_column(String(12), server_default="QUEUED")
    delivery_seq: Mapped[int] = mapped_column(Integer, server_default="0")
    fence: Mapped[int] = mapped_column(BigInteger, server_default="0")
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")    # claims (bounded)
    deliveries: Mapped[int] = mapped_column(SmallInteger, server_default="0")  # messages armed (bounded)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))          # scheduled instant snapshot
    eligible_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))     # prepare_at or due_at
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    first_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DispatchOutbox(Base):
    """Transactional outbox: written in the SAME transaction as the action it announces. The relay
    leases rows, commits, sends OUTSIDE any transaction, then records ``SENT`` with a conditional update.
    A relay crash between send and record can re-send: consumers treat duplicates as harmless."""

    __tablename__ = "dispatch_outbox"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_dispatch_outbox_message_id"),
        UniqueConstraint("action_id", "delivery_seq", name="uq_dispatch_outbox_action_seq"),
        ForeignKeyConstraint(["action_id", "client_id"], ["dispatch_actions.id", "dispatch_actions.client_id"],
                             name="fk_dispatch_outbox_action"),
        CheckConstraint(_in("status", OUTBOX_STATUSES), name="status_valid"),
        CheckConstraint("status <> 'LEASED' OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
                        name="leased_has_lease"),
        CheckConstraint("status <> 'SENT' OR sent_at IS NOT NULL", name="sent_has_time"),
        Index("ix_dispatch_outbox_pending", "next_attempt_at", postgresql_where=text("status = 'PENDING'")),
        Index("ix_dispatch_outbox_leased", "lease_expires_at", postgresql_where=text("status = 'LEASED'")),
        Index("ix_dispatch_outbox_sent_action", "action_id", postgresql_where=text("status = 'SENT'")),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), default=uuid.uuid4,
                                                  server_default=text("gen_random_uuid()"))
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    action_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    delivery_seq: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), server_default="PENDING")
    send_attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class DispatchExecution(Base):
    """Durable, unique LOCAL completion record: one per (post, revision, generation, step). A duplicate
    consumer hits the unique key and creates no second effect. ``mode`` says what it was ('simulated');
    it never carries a provider container id, media id or a PUBLISHED claim. Append-only."""

    __tablename__ = "dispatch_executions"
    __table_args__ = (
        UniqueConstraint("post_id", "revision_no", "schedule_generation", "step", "work_key",
                         name="uq_dispatch_executions_once"),
        CheckConstraint(_WORK_KEY_CHECK, name="work_key_valid"),
        ForeignKeyConstraint(["action_id", "client_id"], ["dispatch_actions.id", "dispatch_actions.client_id"],
                             name="fk_dispatch_executions_action"),
        CheckConstraint(_in("step", DISPATCH_STEPS), name="step_valid"),
        CheckConstraint("mode IN ('live', 'simulated')", name="mode_valid"),
        Index("ix_dispatch_executions_client", "client_id", text("observed_at DESC")),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    revision_no: Mapped[int] = mapped_column(Integer)
    schedule_generation: Mapped[int] = mapped_column(Integer)
    step: Mapped[str] = mapped_column(String(20))
    work_key: Mapped[str] = mapped_column(String(64), server_default="")
    action_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    fence: Mapped[int] = mapped_column(BigInteger)
    mode: Mapped[str] = mapped_column(String(12))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DispatchDelivery(Base):
    """Every broker message a worker RECEIVED, with what it did about it (append-only). Kept apart from
    executions so 'messages received' and 'logical completions' are counted separately. Forged or
    unknown ids are recorded without a tenant (no foreign key), never acted on."""

    __tablename__ = "dispatch_deliveries"
    __table_args__ = (Index("ix_dispatch_deliveries_action", "action_id"),)
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    action_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    client_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    delivery_seq: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(48))
    worker: Mapped[str | None] = mapped_column(String(80))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class DispatchPause(Base):
    """A durable pause. GLOBAL (operator CLI only), CLIENT or ACCOUNT (one destination identity of a
    client). Released by setting ``released_at``; never deleted. One active pause per target."""

    __tablename__ = "dispatch_pauses"
    __table_args__ = (
        CheckConstraint(_in("scope", PAUSE_SCOPES), name="scope_valid"),
        CheckConstraint(
            "(scope = 'GLOBAL' AND client_id IS NULL AND target_account_id IS NULL) OR "
            "(scope = 'CLIENT' AND client_id IS NOT NULL AND target_account_id IS NULL) OR "
            "(scope = 'ACCOUNT' AND client_id IS NOT NULL AND target_account_id IS NOT NULL "
            "AND target_environment IS NOT NULL)", name="scope_shape"),
        Index("uq_dispatch_pauses_active", "scope", text("coalesce(client_id::text, '')"),
              text("coalesce(target_account_id, '')"), unique=True, postgresql_where=text("released_at IS NULL")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    scope: Mapped[str] = mapped_column(String(8))
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    target_environment: Mapped[str | None] = mapped_column(String(20))
    target_account_id: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(String(200))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_via: Mapped[str] = mapped_column(String(8))   # api | cli
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class DispatchControlEvent(Base):
    """Append-only audit of pauses/resumes and other operator controls (incl. GLOBAL, which has no
    client and therefore cannot live in publish_audit_logs)."""

    __tablename__ = "dispatch_control_events"
    __table_args__ = (Index("ix_dispatch_control_events_client", "client_id", text("created_at DESC")),)
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    actor_via: Mapped[str] = mapped_column(String(8))
    event_type: Mapped[str] = mapped_column(String(40))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class DispatchHeartbeat(Base):
    """Liveness and a small, safe summary per dispatch process (ids/counters/reason codes only)."""

    __tablename__ = "dispatch_heartbeats"
    component: Mapped[str] = mapped_column(String(16), primary_key=True)  # sweep|relay|watchdog|worker|health
    instance: Mapped[str] = mapped_column(String(80), primary_key=True)
    state: Mapped[str] = mapped_column(String(40))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


# --------------------------------------------------------------------------------------------------
# Prompt 6 (migration 0006): simulated publishing. A publication is a NON-transactional external side
# effect: these tables record what was asked, what the provider said, and who held the one send
# authority, so uncertainty can be reconciled instead of re-sent. Provider ids are opaque strings in the
# connection's namespace ('sim:' for the simulator) and are unique per provider environment + account.
# --------------------------------------------------------------------------------------------------
CONTAINER_STATUSES = ("CREATING", "CREATE_UNKNOWN", "IN_PROGRESS", "FINISHED", "ERROR", "EXPIRED", "PUBLISHED",
                      "UNKNOWN")
WIRE_KINDS = ("IMAGE", "REELS", "STORIES", "CAROUSEL", "CAROUSEL_IMAGE", "CAROUSEL_VIDEO")
INTENT_STATUSES = ("COMMITTED", "SENDING", "WITHHELD", "ABANDONED", "CONFIRMED", "CONFIRMED_ID_PENDING", "UNCERTAIN")
RESERVATION_STATUSES = ("HELD", "CONSUMED", "UNCERTAIN", "RELEASED")


class PublishContainer(Base):
    """One provider container build: ordinal 0 = the publishable parent (or the single item), 1..n =
    carousel children in their approved order. ``build`` increases only when a PROVABLY-unsent container
    is rebuilt (expired, failed, or its create response was lost). Never published unless it is the exact
    parent named by a publish intent."""

    __tablename__ = "publish_containers"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_publish_containers_id_client_id"),
        UniqueConstraint("post_id", "revision_no", "schedule_generation", "ordinal", "build",
                         name="uq_publish_containers_build"),
        ForeignKeyConstraint(["post_id", "client_id"], ["scheduled_posts.id", "scheduled_posts.client_id"],
                             name="fk_publish_containers_post"),
        ForeignKeyConstraint(["asset_id", "client_id"], ["upload_assets.id", "upload_assets.client_id"],
                             name="fk_publish_containers_asset"),
        CheckConstraint(_in("status", CONTAINER_STATUSES), name="status_valid"),
        CheckConstraint(_in("wire_kind", WIRE_KINDS), name="wire_kind_valid"),
        CheckConstraint("ordinal >= 0 AND build >= 1 AND polls >= 0", name="counters_valid"),
        CheckConstraint("(ordinal = 0) = (wire_kind NOT IN ('CAROUSEL_IMAGE', 'CAROUSEL_VIDEO'))",
                        name="children_are_items"),
        CheckConstraint("status IN ('CREATING', 'CREATE_UNKNOWN') OR provider_container_id IS NOT NULL",
                        name="created_has_id"),
        CheckConstraint("provider_environment IN ('simulated', 'live')", name="environment_valid"),
        Index("uq_publish_containers_provider_id", "provider_environment", "provider_account_id",
              "provider_container_id", unique=True, postgresql_where=text("provider_container_id IS NOT NULL")),
        Index("ix_publish_containers_post", "post_id", "schedule_generation", "ordinal"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    revision_no: Mapped[int] = mapped_column(Integer)
    schedule_generation: Mapped[int] = mapped_column(Integer)
    ordinal: Mapped[int] = mapped_column(SmallInteger)
    build: Mapped[int] = mapped_column(SmallInteger)
    wire_kind: Mapped[str] = mapped_column(String(16))
    asset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    asset_sha256: Mapped[str | None] = mapped_column(String(64))
    provider_environment: Mapped[str] = mapped_column(String(20))
    provider_account_id: Mapped[str] = mapped_column(Text)
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    connection_generation: Mapped[int] = mapped_column(Integer)
    provider_container_id: Mapped[str | None] = mapped_column(Text)
    children: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))  # parent: ordered child ids
    status: Mapped[str] = mapped_column(String(16), server_default="CREATING")
    provider_status: Mapped[str | None] = mapped_column(String(24))   # last status_code read (validated enum)
    error_code: Mapped[str | None] = mapped_column(String(48))
    polls: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    action_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    provider_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # id received (DB time)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


class PublishIntent(Base):
    """THE final-publish intent of a logical post: at most ONE per post, ever (unique post_id), whatever
    its revision, generation or connection. Only the execution whose transaction inserted it may ever
    move it COMMITTED -> SENDING (conditional on its permit and fence) and issue the one request. Anyone
    else may only read the provider and record evidence against it."""

    __tablename__ = "publish_intents"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_publish_intents_id_client_id"),
        UniqueConstraint("post_id", name="uq_publish_intents_post"),
        UniqueConstraint("permit", name="uq_publish_intents_permit"),
        ForeignKeyConstraint(["post_id", "client_id"], ["scheduled_posts.id", "scheduled_posts.client_id"],
                             name="fk_publish_intents_post"),
        ForeignKeyConstraint(["container_id", "client_id"], ["publish_containers.id", "publish_containers.client_id"],
                             name="fk_publish_intents_container"),
        ForeignKeyConstraint(["action_id", "client_id"], ["dispatch_actions.id", "dispatch_actions.client_id"],
                             name="fk_publish_intents_action"),
        CheckConstraint(_in("status", INTENT_STATUSES), name="status_valid"),
        CheckConstraint("provider_environment IN ('simulated', 'live')", name="environment_valid"),
        CheckConstraint("(status IN ('COMMITTED', 'WITHHELD', 'ABANDONED')) = (send_started_at IS NULL)",
                        name="send_started_consistent"),
        CheckConstraint("status <> 'CONFIRMED' OR provider_media_id IS NOT NULL", name="confirmed_has_media_id"),
        Index("ix_publish_intents_open", "status", postgresql_where=text("status IN ('COMMITTED', 'SENDING')")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    revision_no: Mapped[int] = mapped_column(Integer)
    schedule_generation: Mapped[int] = mapped_column(Integer)
    provider_environment: Mapped[str] = mapped_column(String(20))
    provider_account_id: Mapped[str] = mapped_column(Text)
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    connection_generation: Mapped[int] = mapped_column(Integer)
    container_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    provider_container_id: Mapped[str] = mapped_column(Text)        # the creation_id that may be sent
    action_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    fence: Mapped[int] = mapped_column(BigInteger)
    permit: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))   # send authority token (never in a message)
    sender: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(24), server_default="COMMITTED")
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    send_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome_code: Mapped[str | None] = mapped_column(String(48))
    provider_media_id: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)


EVIDENCE_KINDS = ("CREATE", "STATUS_READ", "PUBLISH_RESPONSE", "RECONCILE_READ", "QUOTA_READ", "SEND_WITHHELD",
                  "SENDER_LOST", "REVIEW_NOTE")


class PublishEvidence(Base):
    """Append-only record of every provider observation and review note (safe fields only: ids, typed
    outcome codes, latency, trace references). Never headers, bodies, captions, URLs or tokens."""

    __tablename__ = "publish_evidence"
    __table_args__ = (
        UniqueConstraint("id", "post_id", name="uq_publish_evidence_id_post"),
        ForeignKeyConstraint(["post_id", "client_id"], ["scheduled_posts.id", "scheduled_posts.client_id"],
                             name="fk_publish_evidence_post"),
        CheckConstraint(_in("kind", EVIDENCE_KINDS), name="kind_valid"),
        Index("ix_publish_evidence_post", "post_id", "id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    intent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    container_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(20))
    outcome: Mapped[str] = mapped_column(String(48))
    provider_status: Mapped[str | None] = mapped_column(String(24))
    provider_media_id: Mapped[str | None] = mapped_column(Text)
    authoritative: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    mode: Mapped[str] = mapped_column(String(12), server_default="simulated")
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    action_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    fence: Mapped[int | None] = mapped_column(BigInteger)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PublishQuotaObservation(Base):
    """A timestamped, validated read of the provider's publishing-quota endpoint for ONE destination
    (provider environment + opaque account id), or the reason it could not be used. Append-only."""

    __tablename__ = "publish_quota_observations"
    __table_args__ = (
        CheckConstraint("provider_environment IN ('simulated', 'live')", name="environment_valid"),
        CheckConstraint("(outcome = 'ok') = (quota_usage IS NOT NULL AND quota_total IS NOT NULL)", name="ok_has_values"),
        CheckConstraint("quota_usage IS NULL OR (quota_usage >= 0 AND quota_total >= 1)", name="values_valid"),
        Index("ix_publish_quota_observations_dest", "provider_environment", "provider_account_id",
              text("observed_at DESC")),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    provider_environment: Mapped[str] = mapped_column(String(20))
    provider_account_id: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(String(32))
    quota_usage: Mapped[int | None] = mapped_column(Integer)
    quota_total: Mapped[int | None] = mapped_column(Integer)
    quota_duration_s: Mapped[int | None] = mapped_column(Integer)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PublishQuotaReservation(Base):
    """One publishable parent's claim on the destination's rolling publication quota (not per child).
    HELD before the intent; CONSUMED on confirmed publication; UNCERTAIN while the outcome is unknown
    (never released blindly; it stops counting only when its rolling window has passed); RELEASED only
    when provably unsent."""

    __tablename__ = "publish_quota_reservations"
    __table_args__ = (
        UniqueConstraint("post_id", name="uq_publish_quota_reservations_post"),
        ForeignKeyConstraint(["post_id", "client_id"], ["scheduled_posts.id", "scheduled_posts.client_id"],
                             name="fk_publish_quota_reservations_post"),
        CheckConstraint(_in("status", RESERVATION_STATUSES), name="status_valid"),
        CheckConstraint("provider_environment IN ('simulated', 'live')", name="environment_valid"),
        Index("ix_publish_quota_reservations_dest", "provider_environment", "provider_account_id", "status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    provider_environment: Mapped[str] = mapped_column(String(20))
    provider_account_id: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12))
    window_s: Mapped[int] = mapped_column(Integer)
    reserved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- Uploaded music and audio mixing (migration 0007) --------------------------------------------------------
class AudioTrack(Base):
    """One entry of a client's music library: a VERIFIED audio asset plus who confirmed the commercial rights to
    use it, when, and on what basis. Nothing can be mixed without this row."""

    __tablename__ = "audio_tracks"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_audio_tracks_id_client_id"),
        UniqueConstraint("asset_id", name="uq_audio_tracks_asset_id"),
        ForeignKeyConstraint(["asset_id", "client_id"], ["upload_assets.id", "upload_assets.client_id"],
                             name="fk_audio_tracks_asset"),
        CheckConstraint(_in("rights_basis", ["owned", "licensed", "royalty_free"]), name="rights_basis_valid"),
        Index("ix_audio_tracks_client", "client_id", text("created_at DESC")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client_accounts.id", ondelete="CASCADE"))
    asset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str] = mapped_column(String(200))
    artist: Mapped[str | None] = mapped_column(String(200))
    rights_basis: Mapped[str] = mapped_column(String(20))
    rights_note: Mapped[str | None] = mapped_column(String(500))
    rights_confirmed_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    rights_confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MediaRender(Base):
    """Durable FFmpeg work (same lease rules as MediaJob). A finished render owns a NEW immutable asset; the
    source video or image and the music file are never modified."""

    __tablename__ = "media_renders"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_media_renders_id_client_id"),
        UniqueConstraint("output_asset_id", name="uq_media_renders_output_asset_id"),
        ForeignKeyConstraint(["post_id", "client_id"], ["scheduled_posts.id", "scheduled_posts.client_id"],
                             name="fk_media_renders_post"),
        ForeignKeyConstraint(["source_asset_id", "client_id"], ["upload_assets.id", "upload_assets.client_id"],
                             name="fk_media_renders_source"),
        ForeignKeyConstraint(["audio_asset_id", "client_id"], ["upload_assets.id", "upload_assets.client_id"],
                             name="fk_media_renders_audio"),
        ForeignKeyConstraint(["output_asset_id", "client_id"], ["upload_assets.id", "upload_assets.client_id"],
                             name="fk_media_renders_output"),
        CheckConstraint(_in("kind", ["VIDEO_MIX", "IMAGE_REEL"]), name="kind_valid"),
        CheckConstraint(_in("status", JOB_STATUSES), name="status_valid"),
        CheckConstraint("(status = 'DONE') = (output_asset_id IS NOT NULL)", name="done_has_output"),
        CheckConstraint("status <> 'RUNNING' OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
                        name="running_has_lease"),
        CheckConstraint("kind <> 'IMAGE_REEL' OR audio_asset_id IS NOT NULL", name="image_reel_has_audio"),
        CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="attempts_valid"),
        Index("ix_media_renders_ready", "run_after", postgresql_where=text("status = 'QUEUED'")),
        Index("ix_media_renders_post", "post_id", text("created_at DESC")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), **UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    post_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(12))
    source_asset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    audio_asset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    config: Mapped[dict] = mapped_column(JSONB)          # validated numbers only (services/audio.py)
    config_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(10), server_default="QUEUED")
    error_code: Mapped[str | None] = mapped_column(String(48))
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, server_default="3")
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    output_asset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **NOW)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
