from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .domain.permissions import Role
from .settings import get_settings


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields (e.g. "role", "client_id") are rejected


class LoginIn(Strict):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class ClientOut(BaseModel):
    client_id: uuid.UUID
    name: str
    slug: str
    timezone: str
    requires_approval: bool
    role: str


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str


class SessionOut(BaseModel):
    user: UserOut
    memberships: list[ClientOut]
    active_client_id: uuid.UUID | None
    csrf_token: str
    mode: Literal["local-only"] = "local-only"
    live_publishing_enabled: bool = False
    instagram_provider_mode: Literal["disabled", "simulated", "live"] = "disabled"
    facebook_available: bool = False   # this server can sign people in with Facebook
    facebook_linked: bool = False
    facebook_only: bool = False      # no other way to sign in to this account


class SignInOptionsOut(BaseModel):
    facebook: bool


class FacebookStartIn(Strict):
    invite: str | None = Field(default=None, min_length=20, max_length=100)


class AuthorizeOut(BaseModel):
    authorize_url: str


class InviteTokenIn(Strict):
    token: str = Field(min_length=20, max_length=100)


class InvitePreviewOut(BaseModel):
    client_name: str
    role: str


class InviteIn(Strict):
    email: str = Field(min_length=3, max_length=320, pattern=r"^\s*[^@\s]+@[^@\s]+\.[^@\s]+\s*$")
    role: Role


class InviteOut(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    expires_at: datetime
    url: str | None = None   # only in the answer that creates it; it cannot be read again


class SelectClientIn(Strict):
    client_id: uuid.UUID


def _check_caption(v: str) -> str:
    limit = get_settings().max_caption_chars
    if len(v) > limit:
        raise ValueError(f"Caption is longer than the local storage limit of {limit} characters.")
    if "\x00" in v:
        raise ValueError("Caption must not contain NUL characters.")
    return v


PostFormat = Literal["FEED_IMAGE", "CAROUSEL", "REEL", "STORY"]
MAX_MEDIA_ITEMS = 50  # request bound only; the per-format limit comes from the validation profile


class AudioChoiceIn(Strict):
    """The sound of a post. ``original``: the media as uploaded. ``mixed``: a finished audio render of this post, whose
    output must be the attached media. ``instagram``: Instagram's own audio, Reels only, when available."""
    mode: Literal["original", "mixed", "instagram"]
    render_id: uuid.UUID | None = None
    audio_id: str | None = Field(default=None, pattern=r"^[0-9]{1,40}$")
    title: str | None = Field(default=None, max_length=300)
    artist: str | None = Field(default=None, max_length=300)
    audio_volume: int = Field(default=100, ge=1, le=100)
    video_volume: int = Field(default=100, ge=1, le=100)

    @model_validator(mode="after")
    def _shape(self) -> AudioChoiceIn:
        if self.mode == "mixed" and self.render_id is None:
            raise ValueError("render_id is required for mixed audio.")
        if self.mode == "instagram" and self.audio_id is None:
            raise ValueError("audio_id is required for Instagram audio.")
        return self

    def stored(self) -> dict:
        """Exactly the fields of the chosen mode; this is what the revision keeps."""
        if self.mode == "mixed":
            return {"mode": "mixed", "render_id": str(self.render_id)}
        if self.mode == "instagram":
            return {"mode": "instagram", "audio_id": self.audio_id, "title": self.title, "artist": self.artist,
                    "audio_volume": self.audio_volume, "video_volume": self.video_volume}
        return {"mode": "original"}


class AudioTrackIn(Strict):
    asset_id: uuid.UUID
    title: str = Field(min_length=1, max_length=200)
    artist: str | None = Field(default=None, max_length=200)
    rights_basis: Literal["owned", "licensed", "royalty_free"]
    rights_note: str | None = Field(default=None, max_length=500, description="Licence reference, e.g. an invoice number.")
    rights_confirmed: Literal[True] = Field(description="The person confirms commercial rights for social media use.")


class AudioTrackOut(BaseModel):
    id: uuid.UUID
    asset_id: uuid.UUID
    title: str
    artist: str | None
    duration_ms: int
    content_type: str
    byte_size: int
    rights_basis: str
    rights_note: str | None
    rights_confirmed_at: datetime
    created_at: datetime


class AudioTrackList(BaseModel):
    items: list[AudioTrackOut]


class AudioRenderIn(Strict):
    source_asset_id: uuid.UUID
    track_id: uuid.UUID | None = None
    start_ms: int = Field(default=0, ge=0, le=3_600_000)
    end_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    music_volume: int = Field(default=100, ge=0, le=100)
    original_volume: int = Field(default=100, ge=0, le=100)
    mute_original: bool = False
    fade_in_ms: int = Field(default=0, ge=0, le=10_000)
    fade_out_ms: int = Field(default=0, ge=0, le=10_000)
    image_to_reel: bool = Field(default=False, description="Required for an image: the result is a video Reel.")
    duration_ms: int | None = Field(default=None, ge=1_000, le=90_000, description="Length of a Reel made from an image.")


class AudioRenderOut(BaseModel):
    id: uuid.UUID
    kind: Literal["VIDEO_MIX", "IMAGE_REEL"]
    status: Literal["QUEUED", "RUNNING", "DONE", "FAILED"]
    source_asset_id: uuid.UUID
    output_asset_id: uuid.UUID | None
    config: dict
    created_at: datetime
    error_code: str | None = None
    error_message: str | None = None


class AudioRenderList(BaseModel):
    items: list[AudioRenderOut]


class AudioCapabilitiesOut(BaseModel):
    accepted_types: list[str] = ["audio/mpeg", "audio/wav", "audio/mp4"]
    max_bytes: int
    max_duration_ms: int
    image_reel_min_ms: int
    image_reel_max_ms: int
    instagram_available: bool
    instagram_unavailable_reason: str | None
    instagram_limitations: list[str]


class InstagramAudioOut(BaseModel):
    audio_id: str
    title: str | None
    artist: str | None
    duration_ms: int | None
    audio_type: str
    artwork_url: str | None
    preview_url: str | None      # temporary; None = Instagram offers no preview for this entry


class InstagramAudioList(BaseModel):
    items: list[InstagramAudioOut]


class DraftCreate(Strict):
    caption: str = ""
    # Prompt 3: ordered VERIFIED asset IDs. Storage keys, paths and URLs are never accepted.
    format: PostFormat | None = None
    media: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_MEDIA_ITEMS)

    _cap = field_validator("caption")(_check_caption)


class DraftUpdate(Strict):
    caption: str
    expected_revision: int = Field(ge=1, description="Revision number the editor last loaded.")
    # Omitted = keep the current revision's value. ``media: []`` detaches everything.
    format: PostFormat | None = None
    media: list[uuid.UUID] | None = Field(default=None, max_length=MAX_MEDIA_ITEMS)
    audio: AudioChoiceIn | None = Field(default=None, description="Omitted = keep it while it still fits the media.")

    _cap = field_validator("caption")(_check_caption)


class TransitionIn(Strict):
    action: str = Field(min_length=1, max_length=40)
    expected_version: int = Field(ge=1)
    revision_no: int | None = Field(
        default=None, ge=1, description="Required for 'approve': the exact revision being approved."
    )


class MediaIssueOut(BaseModel):
    code: str
    message: str
    suggestion: str
    field: str = "media"
    item: int | None = None


class MediaCheckOut(BaseModel):
    state: Literal["none", "incomplete", "complete", "invalid"]
    issues: list[MediaIssueOut] = Field(default_factory=list)
    notes: list[MediaIssueOut] = Field(default_factory=list)


class DraftMediaOut(BaseModel):
    position: int
    asset_id: uuid.UUID
    status: str
    kind: str
    content_type: str
    byte_size: int
    width: int | None
    height: int | None
    rotation: int | None
    duration_ms: int | None
    converted_from: str | None
    display_filename: str | None


class DispatchViewOut(BaseModel):
    """Prompt 5: what the background dispatcher has done / will do for this post (server-rendered)."""
    state: str
    label: str
    tone: str                      # neutral | info | warn | error; there is deliberately no success tone
    simulated: bool = True         # False only for a post scheduled to a live Instagram account
    prepare_at: datetime | None = None      # planned
    due_at: datetime | None = None          # planned
    deadline_at: datetime | None = None     # planned (due + grace, inclusive)
    prepared_at: datetime | None = None     # observed
    handed_off_at: datetime | None = None   # observed
    missed_at: datetime | None = None       # observed
    next_action: str | None = None
    next_action_at: datetime | None = None
    reason: str | None = None
    last_step: str | None = None
    last_step_status: str | None = None
    last_error_code: str | None = None
    attempts: int = 0
    deliveries: int = 0
    retry_at: datetime | None = None
    allowed: list[str] = Field(default_factory=list)
    dispatcher_enabled: bool = False
    # --- Prompt 6: simulated publishing (all ids opaque and simulator-namespaced; nothing real) ---
    publish_mode: str | None = None              # 'simulated' or 'live': where this post is authorized to publish
    publish_stage: str | None = None             # safe stage label (creating_containers, processing, sending...)
    publish_reason: str | None = None            # safe code of the last hold (quota_unavailable, sender_lost...)
    containers: list[PublishContainerOut] = Field(default_factory=list)
    intent: PublishIntentOut | None = None
    provider_media_id: str | None = None
    permalink: str | None = None                 # live only: the published post, as reported by Instagram
    published_at: datetime | None = None         # local confirmation (database time)
    publish_confirmed_at: datetime | None = None
    reconcile_reads: int = 0
    reconcile_budget: int = 0
    can_reconcile: bool = False


class PublishContainerOut(BaseModel):
    ordinal: int
    build: int
    kind: str
    status: str
    polls: int = 0


class PublishIntentOut(BaseModel):
    status: str
    committed_at: datetime
    send_started_at: datetime | None = None
    resolved_at: datetime | None = None
    outcome_code: str | None = None


class ReconcileIn(Strict):
    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=500)


class DispatchPauseIn(Strict):
    """Pause or resume this client's dispatch, or one of its connected Instagram accounts. GLOBAL pauses
    are CLI-only (operators), never HTTP."""
    scope: Literal["client", "account"]
    account_id: str | None = Field(default=None, max_length=64, description="Required for scope=account.")
    reason: str | None = Field(default=None, max_length=200)


class DispatchPauseOut(BaseModel):
    scope: str
    account: str | None = None
    since: datetime | None = None
    changed: bool


class DraftOut(BaseModel):
    id: uuid.UUID
    client_id: uuid.UUID
    status: str
    caption: str
    revision: int
    version: int
    approved_revision: int | None
    target_connection_id: uuid.UUID | None
    scheduled_at: datetime | None
    allowed_actions: list[str]
    created_at: datetime
    updated_at: datetime
    format: str | None = None
    media: list[DraftMediaOut] = Field(default_factory=list)
    media_check: MediaCheckOut = Field(default_factory=lambda: MediaCheckOut(state="none"))
    # --- Prompt 4 ---
    schedule: ScheduleViewOut | None = None
    destination: DestinationOut | None = None
    generation: int = 1
    scheduled_revision: int | None = None
    approved_generation: int | None = None
    external_id: str | None = None
    simulation_only: bool = True  # False on a server where real publishing is switched on
    audio: dict | None = None     # None = the media's own sound
    # --- Prompt 5 ---
    dispatch: DispatchViewOut | None = None


class DraftList(BaseModel):
    items: list[DraftOut]
    limit: int
    offset: int


# --- Prompt 4: scheduling ---------------------------------------------------------------------------
class ScheduleTimeIn(Strict):
    local_date: str = Field(max_length=10, description="YYYY-MM-DD, in the zone below.")
    local_time: str = Field(max_length=5, description="HH:MM (24-hour), in the zone below.")
    timezone: str = Field(max_length=64, description="IANA zone, e.g. Europe/London.")
    utc_offset: str | None = Field(default=None, max_length=6,
                                   description="±HH:MM; required when the wall time happens twice.")


class DestinationIn(Strict):
    """The destination the operator saw and confirmed. A different one is refused, never substituted."""
    connection_id: uuid.UUID
    connection_generation: int = Field(ge=1)


class ScheduleIn(Strict):
    expected_version: int = Field(ge=1)
    when: ScheduleTimeIn
    destination: DestinationIn


class ApproveIn(Strict):
    expected_version: int = Field(ge=1)
    revision_no: int = Field(ge=1, description="The exact revision being approved.")


class VersionIn(Strict):
    expected_version: int = Field(ge=1)


class ScheduleViewOut(BaseModel):
    local_date: str            # as entered, in the original zone
    local_time: str
    timezone: str
    utc_offset: str
    utc: str
    display: dict | None = None  # the same instant in the requested display zone


class DestinationOut(BaseModel):
    connection_id: uuid.UUID
    environment: str
    account_id: str            # opaque provider identity (sim:… locally)
    connection_generation: int
    handle: str | None
    current: bool              # still the client's connected account at the same generation


class ScheduleListOut(BaseModel):
    items: list[DraftOut]
    counts: dict[str, int]
    range_start_utc: str
    range_end_utc: str
    display_timezone: str
    limit: int
    offset: int
    total: int


class ImportPreviewIn(Strict):
    """A month of rows. ``asset_ids`` is the upload set the operator selected: names match ONLY there."""
    csv_text: str = Field(max_length=16 * 1024 * 1024, description="The CSV file's text (UTF-8, BOM allowed).")
    file_name: str | None = Field(default=None, max_length=255)
    asset_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5000)
    disambiguation: dict[str, uuid.UUID] = Field(default_factory=dict, max_length=5000,
                                                 description="file name -> the selected asset it means")
    external_ids: list[str] | None = Field(default=None, max_length=5000,
                                           description="Commit only these rows (a subset needs its own preview).")


class ImportCommitIn(Strict):
    preview_id: uuid.UUID
    content_hash: str = Field(min_length=64, max_length=64, description="The preview's content_hash you reviewed.")
    destination: DestinationIn


DispatchViewOut.model_rebuild()
DraftOut.model_rebuild()
DraftList.model_rebuild()


class MembershipOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str


class MembershipRoleIn(Strict):
    role: Role


class AuditEventOut(BaseModel):
    id: int
    post_id: uuid.UUID | None
    actor_user_id: uuid.UUID | None
    actor_type: str
    event_type: str
    from_status: str | None
    to_status: str | None
    revision_no: int | None
    request_id: str | None
    created_at: datetime


class AssetOut(BaseModel):
    """Verified asset metadata. Never includes the storage key or any internal path."""

    id: uuid.UUID
    kind: str
    content_type: str
    byte_size: int
    created_at: datetime
    status: str = "READY"
    sha256: str | None = None
    width: int | None = None
    height: int | None = None
    rotation: int | None = None
    duration_ms: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    frame_rate_milli: int | None = None
    profile_version: str | None = None
    converted_from: str | None = None
    notes: list[str] = Field(default_factory=list)
    display_filename: str | None = None
    compatibility: dict[str, list[MediaIssueOut]] = Field(
        default_factory=dict, description="Per post format: blocking issues (empty list = compatible).")


# --- Prompt 3: uploads ------------------------------------------------------------------------------

class UploadRequestIn(Strict):
    filename: str = Field(default="", max_length=255, description="Display label only; never an identity.")
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(ge=0, le=10 * 1024**3, description="Exact byte count the browser will send.")
    purpose: PostFormat | Literal["AUDIO"]


class PutInstructionsOut(BaseModel):
    url: str
    method: Literal["PUT"]
    headers: dict[str, str]
    expires_at: datetime
    max_bytes: int


class MediaErrorOut(BaseModel):
    code: str
    message: str
    remedy: str


class UploadOut(BaseModel):
    upload_id: uuid.UUID
    status: str
    purpose: str
    content_type: str
    declared_size: int
    filename: str | None
    generation: int
    replaces_upload_id: uuid.UUID | None
    expires_at: datetime
    error: MediaErrorOut | None = None
    asset: AssetOut | None = None  # only once READY
    put: PutInstructionsOut | None = None  # only in the presign / retry response


# --- Prompt 2: Instagram account connection (safe fields only: never tokens, digests or secrets) ---

RETURN_PATHS = ("/settings/instagram",)  # allowlist for the post-callback redirect


class ConnectStartIn(Strict):
    return_path: Literal["/settings/instagram"] = "/settings/instagram"


class ConnectStartOut(BaseModel):
    attempt_id: uuid.UUID
    authorize_url: str
    expires_at: datetime


class CapabilityOut(BaseModel):
    allowed: bool
    reason: str | None = None


class ConnectionOut(BaseModel):
    id: uuid.UUID
    simulated: bool
    environment: str
    provider: str
    status: str
    username: str | None
    account_type: str | None
    page_name: str | None
    granted_scopes: list[str]
    capabilities: dict[str, CapabilityOut]
    token_class: str | None
    token_expires_at: datetime | None
    token_expiry_known: bool
    data_access_expires_at: datetime | None
    generation: int
    connected_at: datetime | None
    last_health_at: datetime | None
    last_health_status: str | None


class CandidateOut(BaseModel):
    handle: str | None  # opaque, single-use; None when not selectable
    username: str | None
    account_type: str | None
    page_name: str | None
    eligible: bool
    reason: str | None
    reason_message: str | None
    capabilities: dict[str, CapabilityOut]


class SelectionOut(BaseModel):
    attempt_id: uuid.UUID
    expires_at: datetime
    candidates: list[CandidateOut]
    skipped_incomplete: int
    replaces_username: str | None


class AttemptSummaryOut(BaseModel):
    attempt_id: uuid.UUID
    status: str
    failure_code: str | None
    message: str | None
    missing_scopes: list[str]


class ConnectionStatusOut(BaseModel):
    client_id: uuid.UUID
    provider_mode: Literal["disabled", "simulated", "live"]
    provider_label: str
    live_publishing_enabled: bool = False
    state: Literal["disabled", "not_connected", "connected", "temporarily_unavailable", "reconnect_required"]
    connection: ConnectionOut | None
    selection: SelectionOut | None
    last_attempt: AttemptSummaryOut | None
    allowed_actions: list[str]


class SelectIn(Strict):
    handle: str = Field(min_length=16, max_length=200)
    confirm_replace: bool = False


class DisconnectIn(Strict):
    expected_generation: int = Field(ge=1)
    confirm: Literal[True]


class HealthOut(BaseModel):
    status: Literal["ok", "temporarily_unavailable", "reconnect_required"]
    attempts: int
    message: str
    connection: ConnectionOut

