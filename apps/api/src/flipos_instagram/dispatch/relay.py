"""Outbox relay: lease -> commit -> send OUTSIDE any transaction -> conditional record.

1. One short transaction leases a bounded, client-fair batch of PENDING outbox rows (``FOR UPDATE SKIP
   LOCKED``), skipping clients that already have ``DISPATCH_INFLIGHT_PER_CLIENT`` actions delivered but
   unfinished, and abandons rows whose action is no longer the current, queued delivery. It commits.
2. Each message is sent with no database transaction or lock held.
3. ``SENT`` is recorded only ``WHERE lease_token = <ours>``. A crash between 2 and 3 leaves the row
   LEASED; the watchdog returns it to PENDING after the lease and it is sent again. That duplicate is
   harmless: the consumer checks the action's delivery sequence, status and fence in PostgreSQL.
   A broker "ok" proves only that Redis accepted the message, not that anything ran or persisted.
On a broker failure the row goes back to PENDING with a bounded, jittered ``next_attempt_at`` and the
rest of the batch is released untouched (no hammering a broker that is down).
"""

from __future__ import annotations

import logging
import socket
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, exists, func, select, update
from sqlalchemy.orm import Session

from ..models import DispatchAction, DispatchOutbox
from ..settings import get_settings
from . import clock, core, faults

log = logging.getLogger("flipos.dispatch.relay")
Sender = Callable[[dict, str], None]


@dataclass
class RelayResult:
    leased: int = 0
    sent: int = 0
    failed: int = 0
    abandoned: int = 0
    held_back: int = 0

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v}


def owner_id() -> str:
    return f"relay:{socket.gethostname()}:{__import__('os').getpid()}"[:80]


def inflight_by_client(db: Session) -> dict:
    """Delivered-but-unfinished actions per client: claimed, or queued with a SENT current message."""
    sent_current = exists().where(DispatchOutbox.action_id == DispatchAction.id,
                                  DispatchOutbox.delivery_seq == DispatchAction.delivery_seq,
                                  DispatchOutbox.status.in_(("SENT", "LEASED")))
    rows = db.execute(select(DispatchAction.client_id, func.count()).where(
        (DispatchAction.status == "CLAIMED") | ((DispatchAction.status == "QUEUED") & sent_current))
        .group_by(DispatchAction.client_id)).all()
    return dict(rows)


def lease_batch(db: Session, owner: str, res: RelayResult) -> list[tuple[int, uuid.UUID, dict]]:
    s = get_settings()
    now = clock.db_time(db)
    # Abandon announcements of actions that are no longer current (superseded, finished, re-armed).
    stale = db.execute(update(DispatchOutbox).where(
        DispatchOutbox.status == "PENDING",
        ~exists().where(DispatchAction.id == DispatchOutbox.action_id, DispatchAction.status == "QUEUED",
                        DispatchAction.delivery_seq == DispatchOutbox.delivery_seq),
    ).values(status="ABANDONED", last_error_code="not_current"))
    res.abandoned += stale.rowcount or 0
    inflight = inflight_by_client(db)
    room_left: dict = {}
    candidates = db.execute(
        select(DispatchOutbox).where(DispatchOutbox.status == "PENDING", DispatchOutbox.next_attempt_at <= now)
        .order_by(DispatchOutbox.next_attempt_at, DispatchOutbox.id).limit(s.dispatch_relay_batch * 4)
        .with_for_update(skip_locked=True)).scalars().all()
    chosen: list[DispatchOutbox] = []
    for row in candidates:
        room = room_left.setdefault(row.client_id, s.dispatch_inflight_per_client - inflight.get(row.client_id, 0))
        if room <= 0:
            res.held_back += 1
            continue
        room_left[row.client_id] = room - 1
        chosen.append(row)
        if len(chosen) >= s.dispatch_relay_batch:
            break
    out = []
    for row in chosen:
        token = uuid.uuid4()
        db.execute(update(DispatchOutbox).where(DispatchOutbox.id == row.id, DispatchOutbox.status == "PENDING")
                   .values(status="LEASED", lease_owner=owner, lease_token=token,
                           lease_expires_at=now + timedelta(seconds=s.dispatch_relay_lease_seconds)))
        payload = {"v": 1, "action_id": str(row.action_id), "client_id": str(row.client_id),
                   "seq": row.delivery_seq, "message_id": str(row.message_id)}
        out.append((row.id, token, payload))
    res.leased += len(out)
    return out


def relay_once(db_factory, sender: Sender, owner: str | None = None) -> RelayResult:
    owner = owner or owner_id()
    res = RelayResult()
    with db_factory() as db:
        batch = lease_batch(db, owner, res)
        db.commit()
    for i, (row_id, token, payload) in enumerate(batch):
        faults.hit("relay.before_send", action_id=payload["action_id"])
        try:
            sender(payload, payload["message_id"])  # no transaction, no lock held here
        except Exception as e:
            code = "broker_unavailable"
            log.warning("relay send failed code=%s error=%s outbox_id=%s", code, type(e).__name__, row_id)
            with db_factory() as db:
                now = clock.db_time(db)
                row = db.execute(select(DispatchOutbox.send_attempts).where(DispatchOutbox.id == row_id)).scalar_one()
                db.execute(update(DispatchOutbox).where(DispatchOutbox.id == row_id, DispatchOutbox.lease_token == token)
                           .values(status="PENDING", lease_owner=None, lease_token=None, lease_expires_at=None,
                                   send_attempts=DispatchOutbox.send_attempts + 1, last_error_code=code,
                                   next_attempt_at=now + core.backoff(row + 1)))
                # release the rest of the batch untouched: try again on a later tick
                rest = [r for r, _, _ in batch[i + 1:]]
                if rest:
                    db.execute(update(DispatchOutbox).where(DispatchOutbox.id.in_(rest),
                                                            DispatchOutbox.status == "LEASED",
                                                            DispatchOutbox.lease_owner == owner)
                               .values(status="PENDING", lease_owner=None, lease_token=None, lease_expires_at=None))
                db.commit()
            res.failed += 1
            break
        faults.hit("relay.after_send", action_id=payload["action_id"])
        with db_factory() as db:
            done = db.execute(update(DispatchOutbox).where(
                and_(DispatchOutbox.id == row_id, DispatchOutbox.lease_token == token,
                     DispatchOutbox.status == "LEASED"))
                .values(status="SENT", sent_at=clock.db_time(db), lease_token=None, lease_expires_at=None,
                        send_attempts=DispatchOutbox.send_attempts + 1, last_error_code=None))
            db.commit()
            if done.rowcount:
                res.sent += 1
    return res
