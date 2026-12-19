"""Durable pause controls: GLOBAL (privileged CLI only), CLIENT and ACCOUNT (HTTP, admin of that client).

A pause takes the pause gate EXCLUSIVELY (see ``core`` lock protocol) before writing, so once ``pause``
returns, no claim or final handoff that has not yet read the pause table can proceed, and any that were
mid-flight have finished. A resume only lifts the pause: every affected post is re-evaluated by the next
sweep against the deadline, revision, approval and destination (expired unsent work becomes MISSED).
A pause can never undo anything already accepted elsewhere; in this phase nothing is sent anywhere.
"""

from __future__ import annotations

import uuid

from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models import DispatchControlEvent, DispatchPause
from . import clock, core


def _gate(db: Session, scope: str, client_id: uuid.UUID | None) -> None:
    if scope == "GLOBAL":
        core.lock_global_gate(db)
    else:
        core.lock_pause_gate(db, client_id, exclusive=True)


def _match(scope: str, client_id, environment, account_id):
    q = [DispatchPause.scope == scope, DispatchPause.released_at.is_(None)]
    if scope != "GLOBAL":
        q.append(DispatchPause.client_id == client_id)
    if scope == "ACCOUNT":
        q += [DispatchPause.target_environment == environment, DispatchPause.target_account_id == account_id]
    return q


def pause(db: Session, *, scope: str, client_id: uuid.UUID | None = None, environment: str | None = None,
          account_id: str | None = None, reason: str | None, actor_user_id: uuid.UUID | None, via: str) -> tuple[
        DispatchPause, bool]:
    """Returns (the active pause, created?). Idempotent: an existing active pause is returned."""
    _gate(db, scope, client_id)
    row = db.execute(pg_insert(DispatchPause).values(
        scope=scope, client_id=client_id, target_environment=environment if scope == "ACCOUNT" else None,
        target_account_id=account_id if scope == "ACCOUNT" else None, reason=(reason or None) and reason[:200],
        created_by_user_id=actor_user_id, created_via=via).on_conflict_do_nothing().returning(DispatchPause)
    ).scalar_one_or_none()
    created = row is not None
    if row is None:
        row = db.execute(select(DispatchPause).where(*_match(scope, client_id, environment, account_id))).scalar_one()
    else:
        db.execute(insert(DispatchControlEvent).values(
            client_id=client_id, actor_user_id=actor_user_id, actor_via=via, event_type=f"dispatch.pause.{scope.lower()}",
            details={"pause_id": str(row.id), "account": account_id if scope == "ACCOUNT" else None,
                     "at": clock.db_time(db).isoformat()}))
    return row, created


def resume(db: Session, *, scope: str, client_id: uuid.UUID | None = None, environment: str | None = None,
           account_id: str | None = None, actor_user_id: uuid.UUID | None, via: str) -> int:
    _gate(db, scope, client_id)
    now = clock.db_time(db)
    ids = db.execute(update(DispatchPause).where(*_match(scope, client_id, environment, account_id))
                     .values(released_at=now, released_by_user_id=actor_user_id)
                     .returning(DispatchPause.id)).scalars().all()
    if ids:
        db.execute(insert(DispatchControlEvent).values(
            client_id=client_id, actor_user_id=actor_user_id, actor_via=via, event_type=f"dispatch.resume.{scope.lower()}",
            details={"pause_ids": [str(i) for i in ids], "at": now.isoformat()}))
    return len(ids)


def active(db: Session, client_id: uuid.UUID) -> list[DispatchPause]:
    return list(db.execute(select(DispatchPause).where(
        DispatchPause.released_at.is_(None),
        (DispatchPause.scope == "GLOBAL") | (DispatchPause.client_id == client_id))
        .order_by(DispatchPause.created_at)).scalars())
