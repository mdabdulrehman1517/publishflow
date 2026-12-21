"""Typed, documented API errors. Every error body has the same safe shape:

    {"error": {"code": "...", "message": "...", "fields": [{"path": "body.caption", ...}], "request_id": "..."}}
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class ErrorCode(StrEnum):
    UNAUTHENTICATED = "unauthenticated"
    INVALID_CREDENTIALS = "invalid_credentials"
    CSRF_FAILED = "csrf_failed"
    ORIGIN_NOT_ALLOWED = "origin_not_allowed"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    VALIDATION_FAILED = "validation_failed"
    IDEMPOTENCY_KEY_REQUIRED = "idempotency_key_required"
    IDEMPOTENCY_KEY_REUSED = "idempotency_key_reused"
    REVISION_CONFLICT = "revision_conflict"
    VERSION_CONFLICT = "version_conflict"
    INVALID_TRANSITION = "invalid_transition"
    NOT_SCHEDULABLE = "not_schedulable"
    LAST_ADMIN = "last_admin"
    ALREADY_MEMBER = "already_member"
    ONLY_SIGN_IN = "only_sign_in"
    RATE_LIMITED = "rate_limited"
    NOT_READY = "not_ready"
    INTERNAL = "internal_error"
    # Prompt 2: account connection
    PROVIDER_DISABLED = "provider_disabled"
    TOKEN_KEY_UNAVAILABLE = "token_key_unavailable"
    ATTEMPT_NOT_OPEN = "attempt_not_open"
    SELECTION_EXPIRED = "selection_expired"
    ACCOUNT_INELIGIBLE = "account_ineligible"
    CAPABILITY_UNSUPPORTED = "capability_unsupported"
    REPLACEMENT_REQUIRES_CONFIRMATION = "replacement_requires_confirmation"
    CONNECTION_CHANGED = "connection_changed"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_REJECTED = "provider_rejected"
    NOT_CONNECTED = "not_connected"
    INVALID_SIGNATURE = "invalid_signature"
    # Prompt 3: media
    STORAGE_UNAVAILABLE = "storage_unavailable"
    STORAGE_FULL = "storage_full"
    UPLOAD_NOT_OPEN = "upload_not_open"
    UPLOAD_EXPIRED = "upload_expired"
    UPLOAD_INCOMPLETE = "upload_incomplete"
    TOO_LARGE = "too_large"
    QUOTA_EXCEEDED = "quota_exceeded"
    TOO_MANY_UPLOADS = "too_many_uploads"
    UNSUPPORTED_TYPE = "unsupported_type"
    MEDIA_REJECTED = "media_rejected"
    MEDIA_INVALID = "media_invalid"
    ASSET_UNAVAILABLE = "asset_unavailable"
    RANGE_NOT_SATISFIABLE = "range_not_satisfiable"
    # Prompt 4: scheduling and import
    TARGET_CHANGED = "target_changed"
    APPROVAL_STALE = "approval_stale"
    PREVIEW_STALE = "preview_stale"
    PREVIEW_COMMITTED = "preview_committed"
    IMPORT_INVALID = "import_invalid"
    IMPORT_TOO_LARGE = "import_too_large"
    # Prompt 6: simulated publishing
    PUBLISH_IN_FLIGHT = "publish_in_flight"


class FieldError(BaseModel):
    path: str
    code: str
    message: str


class ErrorBody(BaseModel):
    code: ErrorCode
    message: str
    fields: list[FieldError] = Field(default_factory=list)
    request_id: str
    details: dict | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class AppError(Exception):
    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        fields: list[FieldError] | None = None,
        details: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields or []
        self.details = details
        self.headers = headers or {}


def not_found(what: str = "Resource") -> AppError:
    # Same answer for "does not exist" and "belongs to another tenant": no existence oracle.
    return AppError(404, ErrorCode.NOT_FOUND, f"{what} not found.")


def forbidden() -> AppError:
    return AppError(403, ErrorCode.FORBIDDEN, "Your role does not allow this action.")


def unauthenticated() -> AppError:
    return AppError(401, ErrorCode.UNAUTHENTICATED, "Sign in required.")


# Reusable OpenAPI response declarations.
def err(*codes: int) -> dict[int | str, dict]:
    return {c: {"model": ErrorResponse, "description": _DESC.get(c, "Error")} for c in codes}


_DESC = {
    400: "Bad request",
    401: "Not signed in or session expired",
    403: "Authenticated but not allowed (role, CSRF or origin)",
    404: "Not found (also returned for another tenant's resource)",
    409: "Conflict (stale revision/version, idempotency key reuse, invalid transition)",
    422: "Validation failed",
    429: "Rate limited",
    413: "Payload larger than declared or allowed",
    416: "Requested range not satisfiable",
    502: "Provider returned an error (safe category only)",
    503: "Dependency unavailable",
    507: "Storage full",
}
