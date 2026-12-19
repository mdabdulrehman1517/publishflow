"""Prompt 4 pure units: time resolution, CSV reading/writing and the dispatch eligibility predicate."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from flipos_instagram.models import InstagramConnection, ScheduledPost
from flipos_instagram.scheduling import csvio, eligibility, timeresolve
from flipos_instagram.scheduling.timeresolve import TimeProblem


def _code(fn):
    with pytest.raises(TimeProblem) as e:
        fn()
    return e.value.code


def test_time_rules():
    assert _code(lambda: timeresolve.resolve("2027-03-28", "01:30", "Europe/London")) == "nonexistent_local_time"
    assert _code(lambda: timeresolve.resolve("2027-10-31", "01:30", "Europe/London")) == "ambiguous_local_time"
    a = timeresolve.resolve("2027-10-31", "01:30", "Europe/London", "+01:00")
    b = timeresolve.resolve("2027-10-31", "01:30", "Europe/London", "+00:00")
    assert (a.utc, b.utc) == (datetime(2027, 10, 31, 0, 30, tzinfo=UTC), datetime(2027, 10, 31, 1, 30, tzinfo=UTC))
    k = timeresolve.resolve("2027-01-01", "00:15", "Asia/Kolkata")
    assert k.utc == datetime(2026, 12, 31, 18, 45, tzinfo=UTC) and k.offset_text == "+05:30"
    assert timeresolve.local_view(k.utc, "Asia/Kolkata")["local_date"] == "2027-01-01"
    assert timeresolve.local_view(k.utc, "UTC")["local_date"] == "2026-12-31"
    for args, code in ((("2027-02-29", "09:00", "UTC"), "invalid_date"), (("2027-1-01", "09:00", "UTC"), "invalid_date"),
                       (("2027-01-01", "9:00", "UTC"), "invalid_time"), (("2027-01-01", "09:00", "Nowhere/X"),
                                                                         "unknown_timezone"),
                       (("2027-01-01", "09:00", "UTC", "+14:30"), "invalid_offset"),
                       (("2027-01-01", "09:00", "UTC", "+01:00"), "offset_mismatch")):
        assert _code(lambda a=args: timeresolve.resolve(*a)) == code, args
    assert timeresolve.resolve("2028-02-29", "23:59", "Pacific/Kiritimati").offset_text == "+14:00"
    # months are half-open intervals between local month starts; a midnight inside a gap still works
    s, e = timeresolve.month_bounds(2027, 1, "Asia/Kolkata")
    assert (s, e) == (datetime(2026, 12, 31, 18, 30, tzinfo=UTC), datetime(2027, 1, 31, 18, 30, tzinfo=UTC))
    s, e = timeresolve.month_bounds(2027, 3, "Europe/London")
    assert e - s == timedelta(days=31, hours=-1)
    gs, _ = timeresolve.month_bounds(2027, 4, "America/Santiago")  # DST change at local midnight (no 00:00)
    assert timeresolve.local_view(gs, "America/Santiago")["local_date"] == "2027-04-01"


def test_csv_reader_is_strict_and_unicode_safe():
    lim = dict(max_bytes=100_000, max_rows=10, max_field_chars=500)
    head = ",".join(csvio.HEADER) + "\r\n"
    body = 'a-1,IMAGE,x.jpg,"Hi, there\nline ""two"" ☕",#a,2027-01-01,09:00,UTC,\r\n\r\n'
    p = csvio.parse("\ufeff" + head + body, **lim)
    assert p.bom and p.blank_lines == 1 and len(p.rows) == 1
    assert p.rows[0].values["caption"] == 'Hi, there\nline "two" ☕' and p.rows[0].line == 2
    short = csvio.parse(head + "a-1,IMAGE\r\n", **lim)
    assert short.rows[0].problems[0][0] == "wrong_field_count"
    for text, code in ((head + 'a,"open\r\n', "malformed_csv"), ("", "empty_file"),
                       ("external_id,format\r\n", "header_mismatch"), (head.replace("format", " format"),
                                                                       "header_mismatch"),
                       (head + "a\x00b\r\n", "malformed_csv"), (head + "a\r\n" * 11, "too_many_rows")):
        with pytest.raises(csvio.CsvRejected) as e:
            csvio.parse(text, **lim)
        assert e.value.code == code, text[:40]
    with pytest.raises(csvio.CsvRejected) as e:
        csvio.parse(head + "x" * 200_000, **lim)
    assert e.value.code == "file_too_large" and e.value.too_large


def test_csv_writer_neutralises_formulas():
    out = csvio.write([["=1+1", "+cmd", "-2", "@SUM(A1)", "\tx", "ok", "\uff1dfull", None]])
    assert out.startswith("\ufeff")
    assert out.lstrip("\ufeff").strip() == '"\'=1+1","\'+cmd","\'-2","\'@SUM(A1)","\'\tx","ok","\'\uff1dfull",""'
    assert csvio.template().lstrip("\ufeff").splitlines()[0] == ",".join(f'"{h}"' for h in csvio.HEADER)


def _pair(**over):
    cid = uuid.uuid4()
    conn = InstagramConnection(id=uuid.uuid4(), client_id=cid, environment="simulated", status="ACTIVE",
                               provider_account_id="sim:1784", generation=3)
    post = ScheduledPost(id=uuid.uuid4(), client_id=cid, status="PENDING", current_revision_no=4,
                         scheduled_revision_no=4, generation=7, scheduled_at=datetime(2027, 1, 5, 9, tzinfo=UTC),
                         target_connection_id=conn.id, target_environment="simulated", target_account_id="sim:1784",
                         target_connection_generation=3, approved_revision_no=4, approved_generation=7)
    for k, v in over.items():
        setattr(conn if k.startswith("conn_") else post, k.removeprefix("conn_"), v)
    return post, conn


def test_eligibility_predicate_rejects_every_stale_or_unsafe_task():
    due = datetime(2027, 1, 5, 9, tzinfo=UTC)
    post, conn = _pair()
    task = eligibility.task_for(post)
    assert eligibility.evaluate(post, conn, task, now=due, requires_approval=True).eligible
    cases = {
        "not_due": ({}, dict(now=due - timedelta(seconds=1))),
        "not_pending": ({"status": "AWAITING_APPROVAL"}, {}),
        "stale_generation": ({"generation": 8}, {}),
        "stale_revision": ({"current_revision_no": 5, "scheduled_revision_no": 5}, {}),
        "approval_missing": ({"approved_generation": 6}, {}),
        "target_changed": ({"conn_provider_account_id": "sim:other"}, {}),
        "target_not_schedulable": ({"conn_environment": "local-seed", "target_environment": "local-seed"}, {}),
        "target_unavailable": ({"conn_status": "NEEDS_REAUTH"}, {}),
        "connection_generation_changed": ({"conn_generation": 4}, {}),
    }
    for reason, (over, kw) in cases.items():
        p, c = _pair(**over)
        p.id, c.id, c.client_id = post.id, conn.id, post.client_id
        p.target_connection_id, p.client_id = conn.id, post.client_id
        t = eligibility.DispatchTask(post.id, 4, 7, 3)
        got = eligibility.evaluate(p, c, t, now=kw.get("now", due), requires_approval=True)
        assert got.reason == reason, (reason, got)
    # a simulated id can never qualify as a live destination
    p, c = _pair(conn_environment="live", target_environment="live")
    p.target_connection_id, c.client_id = c.id, p.client_id
    assert eligibility.evaluate(p, c, eligibility.task_for(p), now=due, requires_approval=False,
                                live_publishing_enabled=True).reason == "target_not_schedulable"
    # a task minted before any change of generation never qualifies again
    old = eligibility.DispatchTask(post.id, 4, 6, 3)
    assert eligibility.evaluate(post, conn, old, now=due, requires_approval=True).reason == "stale_generation"
    assert eligibility.evaluate(post, None, task, now=due, requires_approval=False).reason == "target_missing"
