"""Prompt 4 test helpers: a frozen scheduling clock, a connected simulated destination, named uploads,
and the monthly CSV fixture (January 2027, 31 rows, one 3-item carousel)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf
from tests.support import month_fixtures, simflow

FROZEN = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
HEADER = month_fixtures.HEADER


class Clock:
    def __init__(self, at: datetime):
        self.at = at

    def advance(self, **kw) -> None:
        from datetime import timedelta

        self.at = self.at + timedelta(**kw)


def freeze(monkeypatch, at: datetime = FROZEN) -> Clock:
    """Both the app clock and 'database time' used by scheduling decisions follow this clock."""
    from flipos_instagram.scheduling import clock

    c = Clock(at)
    monkeypatch.setattr(clock, "now", lambda: c.at)
    monkeypatch.setattr(clock, "db_now", lambda db: c.at)
    return c


def connect(world, session_for, sim, *, who="alice", client="a", username="acme_roastery_sim", person="avery"):
    """Returns (session, client_id, destination) after explicitly connecting a simulated account."""
    s = session_for(world.email(who), world.password)
    cid = str(world.clients[client].id)
    conn = simflow.connect(s, sim, cid, person=person, username=username)["connection"]
    return s, cid, {"connection_id": conn["id"], "connection_generation": conn["generation"]}


def images(s, cid, names: list[str], purpose: str = "CAROUSEL") -> dict[str, str]:
    """Upload one distinct, verified JPEG per name (through the real upload + worker pipeline)."""
    out = {}
    for i, name in enumerate(names):
        r = mf.upload(s, cid, fx.jpeg(1080, 1080, color=(20 + 7 * i % 230, 80, 40)), "image/jpeg", purpose,
                      filename=name)
        assert r["status"] == "READY", r
        out[name] = r["asset"]["id"]
    return out


def when(date: str, time: str, tz: str = "Europe/London", offset: str | None = None) -> dict:
    w = {"local_date": date, "local_time": time, "timezone": tz}
    if offset is not None:
        w["utc_offset"] = offset
    return w


def schedule(s, cid, draft: dict, dest: dict, w: dict, *, op: str = "schedule", key: str | None = None):
    return s.client.post(f"/api/clients/{cid}/drafts/{draft['id']}/{op}", headers=s.h(key),
                         json={"expected_version": draft["version"], "when": w, "destination": dest})


def image_draft(s, cid, asset: str, caption: str = "hello") -> dict:
    r = mf.create_draft(s, cid, caption=caption, fmt="FEED_IMAGE", media=[asset])
    assert r.status_code == 201, r.text
    return r.json()


# --- the monthly CSV ---------------------------------------------------------------------------------
MONTH_FILES = month_fixtures.FILES
CAROUSEL_ROW = month_fixtures.CAROUSEL_ROW


def month_rows(*, missing_row: int | None = None, tz: str = "Europe/London") -> list[list]:
    """January 2027 (the month after the frozen clock): acme-2027-01-01 ... acme-2027-01-31."""
    return month_fixtures.month_rows(2027, 1, missing_row=missing_row, tz=tz)


def to_csv(rows: list[list], header: list[str] = HEADER, bom: bool = False) -> str:
    return month_fixtures.to_csv(rows, header, bom)


def preview(s, cid, csv_text: str, asset_ids, **extra):
    return s.client.post(f"/api/clients/{cid}/imports/previews", headers=s.h(),
                         json={"csv_text": csv_text, "file_name": "january.csv", "asset_ids": list(asset_ids), **extra})


def commit(s, cid, pv: dict, *, key: str | None = None, dest: dict | None = None):
    d = dest or {"connection_id": pv["destination"]["connection_id"],
                 "connection_generation": pv["destination"]["connection_generation"]}
    return s.client.post(f"/api/clients/{cid}/imports/commits", headers=s.h(key or uuid.uuid4().hex),
                         json={"preview_id": pv["id"], "content_hash": pv["content_hash"], "destination": d})


def all_rows(s, cid, pv: dict) -> list[dict]:
    r = s.client.get(f"/api/clients/{cid}/imports/previews/{pv['id']}?limit=500")
    assert r.status_code == 200, r.text
    return r.json()["rows"]
