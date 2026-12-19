"""Request idempotency scoped to (tenant, target, operation, key).

The receipt is inserted in the same transaction as the effect, guarded by a unique index:
 * Two concurrent identical requests: the second INSERT blocks on the first's uncommitted row, then
   sees the committed receipt and replays it. One effect, one receipt.
 * Same key + different canonical payload: 409 idempotency_key_reused, original resource untouched.
 * Failed attempts (errors, rollbacks) leave no receipt, so the key stays usable.
Replays happen AFTER authentication, CSRF, membership and role checks in the route dependencies.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..errors import AppError, ErrorCode, FieldError
from ..models import IdempotencyReceipt
from ..settings import get_settings

KEY_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")


@dataclass
class Outcome:
    status_code: int
    body: dict
    resource_type: str | None = None
    resource_id: uuid.UUID | None = None


def canonical_hash(operation: str, target: str, payload: dict) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(f"{operation}\n{target}\n{blob}".encode()).hexdigest()


def validate_key(key: str | None, *, required: bool) -> str | None:
    if key is None or key == "":
        if required:
            raise AppError(
                400,
                ErrorCode.IDEMPOTENCY_KEY_REQUIRED,
                "This operation requires an Idempotency-Key header.",
                fields=[FieldError(path="header.Idempotency-Key", code="required", message="Required.")],
            )
        return None
    if not KEY_RE.match(key):
        raise AppError(
            422,
            ErrorCode.VALIDATION_FAILED,
            "Idempotency-Key must be 1-128 characters of letters, digits and . _ : -",
            fields=[FieldError(path="header.Idempotency-Key", code="invalid", message="Invalid format.")],
        )
    return key


def run_idempotent(
    db: Session,
    *,
    client_id: uuid.UUID,
    target: str,
    operation: str,
    key: str | None,
    payload: dict,
    execute: Callable[[], Outcome],
    required: bool = False,
) -> tuple[Outcome, bool]:
    """Run ``execute`` at most once per key. Returns (outcome, replayed). Commits on success."""
    key = validate_key(key, required=required)
    if key is None:
        outcome = execute()
        db.commit()
        return outcome, False

    request_hash = canonical_hash(operation, target, payload)
    ttl = timedelta(hours=get_settings().idempotency_ttl_hours)

    for _ in range(2):
        inserted = db.execute(
            pg_insert(IdempotencyReceipt)
            .values(
                client_id=client_id,
                target=target,
                operation=operation,
                key=key,
                request_hash=request_hash,
                status_code=0,
                response_body={},
                expires_at=func.now() + ttl,
            )
            .on_conflict_do_nothing(constraint="uq_idempotency_receipts_scope")
            .returning(IdempotencyReceipt.id)
        ).scalar_one_or_none()

        if inserted is not None:
            outcome = execute()
            db.execute(
                update(IdempotencyReceipt)
                .where(IdempotencyReceipt.id == inserted)
                .values(
                    status_code=outcome.status_code,
                    response_body=outcome.body,
                    resource_type=outcome.resource_type,
                    resource_id=outcome.resource_id,
                )
            )
            db.commit()
            return outcome, False

        existing = db.execute(
            select(IdempotencyReceipt).where(
                IdempotencyReceipt.client_id == client_id,
                IdempotencyReceipt.target == target,
                IdempotencyReceipt.operation == operation,
                IdempotencyReceipt.key == key,
            )
        ).scalar_one()
        expired = db.execute(select(existing.expires_at <= func.now())).scalar_one()
        if expired:
            db.execute(delete(IdempotencyReceipt).where(IdempotencyReceipt.id == existing.id))
            continue
        if existing.request_hash != request_hash:
            raise AppError(
                409,
                ErrorCode.IDEMPOTENCY_KEY_REUSED,
                "This Idempotency-Key was already used with a different request.",
                details={"resource_type": existing.resource_type, "resource_id": str(existing.resource_id)},
            )
        db.rollback()
        return (
            Outcome(existing.status_code, existing.response_body, existing.resource_type, existing.resource_id),
            True,
        )
    raise AppError(409, ErrorCode.IDEMPOTENCY_KEY_REUSED, "Idempotency-Key could not be bound; retry.")
