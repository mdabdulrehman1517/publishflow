from __future__ import annotations

import os
import secrets

import pytest

# --- environment must be set BEFORE the app package is imported ---------------------------------
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("SESSION_SECRET", secrets.token_hex(32))
os.environ.setdefault("CORS_ORIGINS", "http://localhost:3000")
os.environ["LIVE_PUBLISHING_ENABLED"] = "false"
os.environ["LOCAL_USER_PASSWORD"] = secrets.token_urlsafe(18)  # random per run, never in source
assert "DATABASE_URL" in os.environ, "DATABASE_URL must point at the dev PostgreSQL server"
# Prompt 2: tests never reuse the developer's keys or secrets, and start in the default (disabled) mode.
import base64  # noqa: E402

os.environ["INSTAGRAM_PROVIDER_MODE"] = "disabled"
os.environ["TOKEN_ENCRYPTION_KEYS"] = "t1:" + base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
os.environ["TOKEN_ENCRYPTION_ACTIVE_KEY"] = "t1"
os.environ["SIM_CLIENT_SECRET"] = secrets.token_hex(16)
os.environ["SIM_CLIENT_ID"] = "flipos-local-sim"
os.environ["SIM_REDIRECT_URIS"] = "http://localhost:3000/api/instagram/callback"
os.environ["PUBLIC_WEB_ORIGIN"] = "http://localhost:3000"
os.environ["HEALTH_RETRY_BACKOFF_SECONDS"] = "0"
for _k in ("META_APP_ID", "META_APP_SECRET"):
    os.environ.pop(_k, None)
# Prompt 3: an isolated, throwaway media root (never the flipos_media volume) and a test-only signing key.
import shutil  # noqa: E402
import tempfile  # noqa: E402

_MEDIA_ROOT = tempfile.mkdtemp(prefix="flipos-test-media-")
os.environ["STORAGE_BACKEND"] = "local"
os.environ["MEDIA_ROOT"] = _MEDIA_ROOT
os.environ["MEDIA_SCRATCH_DIR"] = _MEDIA_ROOT + "-scratch"
os.environ["MEDIA_SIGNING_KEY"] = secrets.token_hex(32)
os.environ["MEDIA_PUBLIC_BASE_URL"] = "http://localhost:3000"
for _k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET", "R2_ENDPOINT"):
    os.environ.pop(_k, None)
assert not _MEDIA_ROOT.startswith("/data/media")

from tests.support import hangwatch  # noqa: E402
from tests.support.hangwatch import pytest_runtest_protocol  # noqa: E402, F401  (hook: tracks the running test)

hangwatch.install()  # Prompt 4: bounded run; diagnostics are captured before anything is terminated

from tests.support import netguard  # noqa: E402

netguard.install()  # any non-local DNS lookup fails the call and is recorded (T2-10)

from tests.support import pgtest  # noqa: E402

_TEST_DB = pgtest.create_database()
os.environ["DATABASE_URL"] = pgtest.url_for(_TEST_DB)
pgtest.upgrade(os.environ["DATABASE_URL"])


def pytest_unconfigure(config):
    from flipos_instagram.db import get_engine

    get_engine().dispose()
    pgtest.drop_database(_TEST_DB)
    shutil.rmtree(_MEDIA_ROOT, ignore_errors=True)
    shutil.rmtree(_MEDIA_ROOT + "-scratch", ignore_errors=True)


from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from flipos_instagram.db import get_engine, get_sessionmaker  # noqa: E402
from flipos_instagram.main import app  # noqa: E402
from flipos_instagram.models import Base  # noqa: E402
from flipos_instagram.security import rate_limiter  # noqa: E402
from tests.support import factories  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_db():
    rate_limiter.reset()
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with get_engine().begin() as c:
        c.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    from flipos_instagram.media import storage as _st

    _st.set_storage_override(None)
    for p in os.scandir(_MEDIA_ROOT):
        shutil.rmtree(p.path, ignore_errors=True) if p.is_dir() else os.unlink(p.path)
    yield
    _st.set_storage_override(None)


@pytest.fixture
def db():
    with get_sessionmaker()() as s:
        yield s


@pytest.fixture
def make_client():
    def _make() -> TestClient:
        return TestClient(app, base_url="http://localhost:3000")

    return _make


@pytest.fixture
def world(db):
    """Two tenants with separate members: alice(admin)/bob(editor) in A, carol(admin) in B."""
    return factories.build_world(db)


@pytest.fixture
def sim(monkeypatch):
    """Simulated provider mode backed by the in-process LOCAL simulator (no sockets)."""
    from tests.support.simflow import make_harness

    h = make_harness(monkeypatch)
    yield h
    h.close()


@pytest.fixture
def session_for(make_client):
    def _login(email: str, password: str) -> factories.Session:
        c = make_client()
        r = c.post("/api/auth/login", json={"email": email, "password": password})
        assert r.status_code == 200, r.text
        return factories.Session(c, r.json()["csrf_token"], r.json())

    return _login
