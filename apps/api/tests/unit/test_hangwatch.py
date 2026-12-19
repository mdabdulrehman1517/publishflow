"""The test watchdog's report is useful and safe (Prompt 4, "bounded suite diagnostics")."""

from __future__ import annotations

import contextlib
import os
import threading
import time

import pytest
from sqlalchemy import text

from flipos_instagram.db import get_engine
from tests.support import hangwatch


def test_report_names_the_test_and_shows_db_waits_without_sql_text_or_secrets():
    secret_literal = "hangwatch-secret-literal-7f3a"
    engine = get_engine()
    holder = engine.connect()
    holder.execute(text("CREATE TABLE IF NOT EXISTS hangwatch_probe (id int PRIMARY KEY, v text)"))
    holder.commit()
    holder.execute(text("INSERT INTO hangwatch_probe VALUES (1, :v) ON CONFLICT DO NOTHING"), {"v": "x"})
    holder.commit()
    holder.execute(text("SELECT 1 FROM hangwatch_probe WHERE id = 1 FOR UPDATE"))  # holds a row lock
    waiter = engine.connect()

    def blocked():
        with contextlib.suppress(Exception):  # cancelled when the holder releases / the test ends
            waiter.execute(text("UPDATE hangwatch_probe SET v = :v WHERE id = 1"), {"v": secret_literal})

    t = threading.Thread(target=blocked, daemon=True)
    t.start()
    time.sleep(0.5)
    try:
        out = hangwatch.report("self-test", write=False)
    finally:
        holder.rollback()
        t.join(5)
        waiter.rollback()
        holder.execute(text("DROP TABLE hangwatch_probe"))
        holder.commit()
        holder.close()
        waiter.close()
    assert "last test: tests/unit/test_hangwatch.py::" in out
    assert "| Lock | transactionid |" in out and "UPDATE" in out  # who waits, on what, statement keyword
    assert "blocked_by" in out and "container: loadavg=" in out and "threads:" in out
    assert secret_literal not in out and "hangwatch_probe SET" not in out  # no SQL text, no values
    assert os.environ["DATABASE_URL"].split("@")[0] not in out  # no credentials from the URL


@pytest.mark.skipif(os.environ.get("FLIPOS_HANGWATCH_DEMO") != "1", reason="opt-in live demonstration")
def test_demo_a_real_hang_is_reported_then_interrupted():
    """Run alone with FLIPOS_HANGWATCH_DEMO=1 FLIPOS_TEST_TIMEOUT=5 FLIPOS_KILL_GRACE=5: the watchdog
    writes the report, then interrupts this deliberately blocked test."""
    engine = get_engine()
    holder, waiter = engine.connect(), engine.connect()
    holder.execute(text("CREATE TABLE IF NOT EXISTS hangwatch_demo (id int PRIMARY KEY)"))
    holder.execute(text("INSERT INTO hangwatch_demo VALUES (1) ON CONFLICT DO NOTHING"))
    holder.commit()
    holder.execute(text("SELECT 1 FROM hangwatch_demo WHERE id = 1 FOR UPDATE"))
    waiter.execute(text("DELETE FROM hangwatch_demo WHERE id = 1"))  # blocks until the watchdog acts
