from flipos_instagram.api import health
from flipos_instagram.db import make_engine


def test_live(make_client):
    r = make_client().get("/health/live")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_ready_ok_when_db_up_and_migrated(make_client):
    r = make_client().get("/health/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready" and body["checks"]["migrations"]["ok"] is True


def test_ready_reports_real_problem_when_db_unreachable(make_client, monkeypatch):
    # T1-04: port 1 refuses connections. The report names the failure class, never the URL/password.
    monkeypatch.setattr(health, "get_engine", lambda: make_engine("postgresql+psycopg://u:topsecret@127.0.0.1:1/x"))
    r = make_client().get("/health/ready")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"]["ok"] is False
    assert body["checks"]["database"]["error"] == "OperationalError"
    assert "topsecret" not in r.text and "127.0.0.1" not in r.text
    # liveness is independent of the database
    assert make_client().get("/health/live").status_code == 200
