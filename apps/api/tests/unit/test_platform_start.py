"""Start-up for hosts with one container per service (flipos start)."""
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from flipos_instagram import platform_start as ps

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def test_one_ended_process_stops_the_rest_and_fails():
    kids = []
    rc = ps.supervise([SLEEP, [sys.executable, "-c", "raise SystemExit(0)"]], threading.Event(), kids.extend)
    assert rc == 1 and all(k.poll() is not None for k in kids)


def test_a_requested_stop_is_clean():
    kids, stop = [], threading.Event()
    threading.Timer(0.7, stop.set).start()
    assert ps.supervise([SLEEP, SLEEP], stop, kids.extend) == 0
    assert all(k.poll() is not None for k in kids)


def test_health_answers_on_port_only_when_ready(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    ready = {"ok": False}
    server = ps._health_server(lambda: ready["ok"])
    url = f"http://127.0.0.1:{port}/health/ready"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(url, timeout=3)
        assert e.value.code == 503
        ready["ok"] = True
        assert urllib.request.urlopen(url, timeout=3).status == 200
    finally:
        server.shutdown()
        time.sleep(0)


def test_role_is_required(monkeypatch):
    monkeypatch.delenv("FLIPOS_ROLE", raising=False)
    assert ps.start() == 2
