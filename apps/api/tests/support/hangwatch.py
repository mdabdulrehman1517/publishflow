"""Bounded test runs with diagnostics captured BEFORE anything is terminated.

Why: one full run in Prompt 3 hung for about two hours and its cause was never found. This plugin
does not fix hangs and does not retry anything; it makes the next one explain itself.

* Per test: if one test runs longer than ``FLIPOS_TEST_TIMEOUT`` seconds (default 180), a report is
  written, then the main thread is interrupted (pytest reports the run as interrupted, the test as
  not passed). If the process is still alive ``FLIPOS_KILL_GRACE`` seconds later (default 30), the
  backends of the throwaway test database are terminated, and after the same grace again the process
  exits with code 124.
* Whole suite: ``FLIPOS_SUITE_TIMEOUT`` seconds (default 1500) since the session started: same steps.
* The report: last test node id and elapsed time; every Python thread's stack (file, line and
  function only: no source lines, no local variables); per-backend state of the TEST database
  (``pg_stat_activity``: state, wait event, transaction/query age, the statement's first keyword
  only, blocking pids, never statement text or parameters); a lock-mode summary; container load,
  cgroup memory/pids and open file count. Written to stderr and to
  ``/app/.test-diagnostics/hang-<timestamp>.txt`` (git-ignored) when that directory is writable.

Set ``FLIPOS_TEST_TIMEOUT=0`` to disable the per-test bound (the suite bound stays).
"""

from __future__ import annotations

import _thread
import os
import sys
import threading
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

import pytest

_state: dict = {"nodeid": None, "started": None, "session_started": time.monotonic(), "fired": False}
_lock = threading.Lock()
DIAG_DIR = Path(os.environ.get("FLIPOS_DIAG_DIR", "/app/.test-diagnostics"))


def _env_seconds(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _threads() -> list[str]:
    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    for ident, frame in sys._current_frames().items():
        if ident == threading.get_ident():
            continue  # the watchdog itself
        out.append(f"--- thread {names.get(ident, '?')} ({ident})")
        # Sanitized: file, line number and function only. Source lines are omitted because a line of code
        # can itself contain a literal; local variables are never read.
        out.extend(f"  {f.filename}:{f.lineno} in {f.name}" for f in traceback.extract_stack(frame))
    return out


def _db_summary() -> list[str]:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        return ["database: DATABASE_URL not set"]
    try:
        import psycopg
        from sqlalchemy.engine import make_url

        u = make_url(url)
        with psycopg.connect(host=u.host, port=u.port or 5432, user=u.username, password=u.password,
                             dbname=u.database, connect_timeout=5, autocommit=True,
                             options="-c statement_timeout=5000") as c:
            rows = c.execute(
                """SELECT pid, coalesce(state, '-'), coalesce(wait_event_type, '-'), coalesce(wait_event, '-'),
                          round(extract(epoch FROM now() - xact_start)::numeric, 1),
                          round(extract(epoch FROM now() - query_start)::numeric, 1),
                          upper(split_part(ltrim(query), ' ', 1)), pg_blocking_pids(pid)
                     FROM pg_stat_activity
                    WHERE datname = current_database() AND pid <> pg_backend_pid()
                    ORDER BY xact_start NULLS LAST""").fetchall()
            locks = c.execute(
                """SELECT l.locktype, l.mode, l.granted, count(*)
                     FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
                    WHERE a.datname = current_database() AND l.pid <> pg_backend_pid()
                    GROUP BY 1, 2, 3 ORDER BY 3, 1, 2""").fetchall()
        out = [f"database: {u.database} backends={len(rows)} (statement keyword only; no SQL text or values)",
               "  pid | state | wait_type | wait_event | xact_age_s | query_age_s | keyword | blocked_by"]
        out += ["  " + " | ".join(str(v) for v in r) for r in rows]
        out.append("  locks: locktype | mode | granted | count")
        out += ["  " + " | ".join(str(v) for v in r) for r in locks]
        return out + _cluster_summary(u)
    except Exception as e:  # diagnostics must never raise
        return [f"database: summary unavailable ({type(e).__name__})"]


def _cluster_summary(u) -> list[str]:
    """Prompt 5: the first reproduced stall (a DROP DATABASE waiting ~5 min for a slow checkpoint) was
    invisible in the per-database view above. So also list every NON-IDLE backend in the whole cluster,
    including background processes (checkpointer, autovacuum...), and the checkpointer statistics.
    Same sanitizing: database name, backend type, wait event, ages and the first keyword only."""
    try:
        import psycopg

        with psycopg.connect(host=u.host, port=u.port or 5432, user=u.username, password=u.password,
                             dbname="postgres", connect_timeout=5, autocommit=True,
                             options="-c statement_timeout=5000") as c:
            rows = c.execute(
                """SELECT pid, coalesce(datname, '-'), backend_type, coalesce(state, '-'),
                          coalesce(wait_event_type, '-'), coalesce(wait_event, '-'),
                          round(extract(epoch FROM now() - query_start)::numeric, 1),
                          CASE WHEN backend_type = 'client backend'
                               THEN upper(split_part(ltrim(query), ' ', 1)) ELSE '-' END
                     FROM pg_stat_activity
                    WHERE pid <> pg_backend_pid()
                      AND (state IS DISTINCT FROM 'idle' OR backend_type <> 'client backend')
                    ORDER BY backend_type, pid""").fetchall()
            try:
                ck = c.execute(
                    """SELECT num_timed, num_requested, round(write_time / 1000)::bigint,
                              round(sync_time / 1000)::bigint, buffers_written FROM pg_stat_checkpointer""").fetchone()
            except Exception:
                ck = None
        out = ["cluster: non-idle backends and background processes",
               "  pid | database | backend_type | state | wait_type | wait_event | query_age_s | keyword"]
        out += ["  " + " | ".join(str(v) for v in r) for r in rows]
        if ck:
            out.append(f"  checkpointer: timed={ck[0]} requested={ck[1]} write_s_total={ck[2]} "
                       f"sync_s_total={ck[3]} buffers_written={ck[4]}")
        return out
    except Exception as e:
        return [f"cluster: summary unavailable ({type(e).__name__})"]


# Other test-support modules (e.g. the Prompt 5 dispatch rig) may register callables that return extra,
# already-sanitized report lines (their subprocesses, a private Redis's state...).
EXTRA_REPORTERS: list = []


def _extra() -> list[str]:
    out: list[str] = []
    for fn in list(EXTRA_REPORTERS):
        try:
            out += list(fn())
        except Exception as e:
            out.append(f"extra reporter failed ({type(e).__name__})")
    return out


def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip().replace("\n", "; ")
    except OSError:
        return "-"


def _container() -> list[str]:
    try:
        fds = len(os.listdir("/proc/self/fd"))
    except OSError:
        fds = -1
    return [f"container: loadavg={_read('/proc/loadavg')}",
            f"  cgroup memory.current={_read('/sys/fs/cgroup/memory.current')} "
            f"memory.max={_read('/sys/fs/cgroup/memory.max')} pids.current={_read('/sys/fs/cgroup/pids.current')}",
            f"  python threads={threading.active_count()} open_fds={fds}"]


def report(reason: str, *, write: bool = True) -> str:
    started = _state["started"]
    elapsed = time.monotonic() - started if started else 0.0
    lines = [f"===== FLIPOS TEST WATCHDOG: {reason} at {datetime.now(UTC).isoformat()} =====",
             f"last test: {_state['nodeid']} elapsed={elapsed:.1f}s "
             f"suite_elapsed={time.monotonic() - _state['session_started']:.1f}s"]
    lines += _db_summary() + _container() + _extra() + ["threads:"] + _threads()
    text = "\n".join(lines) + "\n"
    if not write:
        return text
    err = sys.__stderr__ or sys.stderr  # the real stderr: pytest's capture would swallow it on interrupt
    err.write(text)
    err.flush()
    try:
        DIAG_DIR.mkdir(parents=True, exist_ok=True)
        (DIAG_DIR / f"hang-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.txt").write_text(text)
    except OSError:
        pass
    return text


def _terminate_test_backends() -> None:
    url = os.environ.get("DATABASE_URL", "")
    try:
        import psycopg
        from sqlalchemy.engine import make_url

        u = make_url(url)
        if not (u.database or "").startswith("flipos_test_"):
            return  # never touch anything but the throwaway test database
        with psycopg.connect(host=u.host, port=u.port or 5432, user=u.username, password=u.password,
                             dbname="postgres", connect_timeout=5, autocommit=True) as c:
            c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                      "WHERE datname = %s AND pid <> pg_backend_pid()", (u.database,))
    except Exception:
        pass


def _fire(reason: str) -> None:
    with _lock:
        if _state["fired"]:
            return
        _state["fired"] = True
    report(reason)
    grace = _env_seconds("FLIPOS_KILL_GRACE", 30)
    _thread.interrupt_main()
    time.sleep(grace)
    (sys.__stderr__ or sys.stderr).write("watchdog: still running after interrupt; terminating test-database backends\n")
    _terminate_test_backends()
    time.sleep(grace)
    (sys.__stderr__ or sys.stderr).write("watchdog: exiting with code 124\n")
    (sys.__stderr__ or sys.stderr).flush()
    os._exit(124)


def _loop() -> None:
    per_test = _env_seconds("FLIPOS_TEST_TIMEOUT", 180)
    suite = _env_seconds("FLIPOS_SUITE_TIMEOUT", 1500)
    while not _state["fired"]:
        time.sleep(1)
        now = time.monotonic()
        if suite > 0 and now - _state["session_started"] > suite:
            _fire(f"suite exceeded {suite:.0f}s")
        started = _state["started"]
        if per_test > 0 and started is not None and now - started > per_test:
            _fire(f"test exceeded {per_test:.0f}s")


def install() -> None:
    _state["session_started"] = time.monotonic()
    threading.Thread(target=_loop, name="flipos-hangwatch", daemon=True).start()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    _state["nodeid"], _state["started"] = item.nodeid, time.monotonic()
    yield
    _state["started"] = None
