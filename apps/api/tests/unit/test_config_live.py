"""Deployment configuration: fails closed, names what is missing, never shows a value."""

from __future__ import annotations

import base64
import io
import os

import pytest
from sqlalchemy import select

from flipos_instagram import cli, configcheck
from flipos_instagram.models import Membership, User
from flipos_instagram.security import verify_password
from flipos_instagram.settings import LIVE_AUTHORIZATION_PHRASE, Settings

PROD = {"APP_ENV": "production", "COOKIE_SECURE": "true", "PUBLIC_WEB_ORIGIN": "https://publish.example.com",
        "CORS_ORIGINS": "https://publish.example.com", "LOCAL_USER_PASSWORD": "",
        "TOKEN_ENCRYPTION_KEYS": "k1:" + base64.urlsafe_b64encode(b"k" * 32).decode().rstrip("="),
        "TOKEN_ENCRYPTION_ACTIVE_KEY": "k1"}
R2 = {"STORAGE_BACKEND": "r2", "R2_ACCOUNT_ID": "0123456789abcdef0123456789abcdef", "R2_BUCKET": "publishflow-media",
      "R2_ACCESS_KEY_ID": "AKIDVALUE", "R2_SECRET_ACCESS_KEY": "r2-secret-value"}
META = {"INSTAGRAM_PROVIDER_MODE": "live", "META_APP_ID": "1234567890", "META_APP_SECRET": "meta-secret-value-0001"}
LIVE = {**PROD, **R2, **META, "DISPATCH_ENABLED": "true", "LIVE_PUBLISHING_ENABLED": "true",
        "LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS": "17841400000000001",
        "LIVE_PUBLISHING_AUTHORIZATION": LIVE_AUTHORIZATION_PHRASE}


@pytest.fixture
def env(monkeypatch):
    def use(values: dict) -> None:
        for k, v in values.items():
            monkeypatch.setenv(k, v)
    return use


def test_complete_live_configuration_starts_and_defaults_do_not_publish(env):
    s = Settings()
    assert s.live_publishing_enabled is False and s.publish_config_problem()
    env(LIVE)
    s = Settings()
    assert s.live_publish_problems() == [] and s.publish_target == "live"
    assert s.oauth_callback_url == "https://publish.example.com/api/instagram/callback"


@pytest.mark.parametrize(("change", "name"), [
    ({"META_APP_ID": ""}, "META_APP_ID"), ({"META_APP_SECRET": ""}, "META_APP_SECRET"),
    ({"META_APP_ID": "not-a-number"}, "META_APP_ID"), ({"META_LOGIN_PRODUCT": "instagram_login"}, "META_LOGIN_PRODUCT"),
    ({"META_OAUTH_CALLBACK_URL": "https://other.example/cb"}, "META_OAUTH_CALLBACK_URL"),
    ({"STORAGE_BACKEND": "local"}, "STORAGE_BACKEND"), ({"R2_BUCKET": ""}, "R2_BUCKET"),
    ({"R2_SECRET_ACCESS_KEY": ""}, "R2_SECRET_ACCESS_KEY"), ({"R2_ACCOUNT_ID": "x"}, "R2_ACCOUNT_ID"),
    ({"R2_ENDPOINT": "https://evil.example"}, "R2_ENDPOINT"),
    ({"LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS": ""}, "LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS"),
    ({"LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS": "@handle"}, "LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS"),
    ({"LIVE_PUBLISHING_AUTHORIZATION": "yes"}, "LIVE_PUBLISHING_AUTHORIZATION"),
    ({"DISPATCH_ENABLED": "false"}, "DISPATCH_ENABLED"), ({"TOKEN_ENCRYPTION_KEYS": ""}, "TOKEN_ENCRYPTION_KEYS"),
    ({"PUBLIC_WEB_ORIGIN": "http://publish.example.com", "CORS_ORIGINS": "http://publish.example.com"}, "PUBLIC_WEB_ORIGIN"),
    ({"COOKIE_SECURE": "false"}, "COOKIE_SECURE"), ({"INSTAGRAM_PROVIDER_MODE": "simulated"}, "simulated"),
    ({"PUBLISH_SIMULATION_ENABLED": "true"}, "PUBLISH_SIMULATION_ENABLED"),
    ({"LOCAL_USER_PASSWORD": "sample-password-1"}, "LOCAL_USER_PASSWORD"),
    ({"APP_ENV": "development"}, "APP_ENV"),
])
def test_one_wrong_value_refuses_to_start_and_names_it_without_values(env, capsys, change, name):
    env({**LIVE, **change})
    with pytest.raises(ValueError, match=name) as e:
        Settings()
    assert configcheck.run("live") == 1
    out = capsys.readouterr().out + str(e.value)
    assert name in out
    for secret in ("r2-secret-value", "meta-secret-value-0001", "AKIDVALUE", "sample-password-1", os.environ["SESSION_SECRET"]):
        assert secret not in out


def test_config_check_lists_everything_missing_at_once(env, capsys):
    env({**PROD, "STORAGE_BACKEND": "r2", "INSTAGRAM_PROVIDER_MODE": "live"})
    assert configcheck.run("start") == 1
    out = capsys.readouterr().out
    for name in ("R2_ACCOUNT_ID", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "META_APP_ID", "META_APP_SECRET"):
        assert f"{name} is not set" in out, name
    assert "https://publish.example.com/api/instagram/callback" in out
    env(LIVE)
    assert configcheck.run("live") == 0
    env({"LIVE_PUBLISHING_ENABLED": "false"})
    assert configcheck.run("start") == 0 and configcheck.run("live") == 1


def test_development_only_routes_are_absent_in_production(env, monkeypatch):
    from fastapi.testclient import TestClient

    from flipos_instagram import settings
    from flipos_instagram.main import app
    env(PROD)
    prod = Settings()
    s = settings.get_settings()
    monkeypatch.setattr(s, "environment", prod.environment)
    c = TestClient(app, base_url="https://publish.example.com")
    assert c.post("/api/provider-events/simulated", content=b"{}").status_code == 404
    assert cli.seed_dev() == 2


def test_first_administrator_and_client(db, monkeypatch, capsys):
    pw = "a long enough passphrase"
    assert cli.main(["create-client", "--slug", "acme", "--name", "Acme", "--timezone", "Asia/Kolkata"]) == 0
    assert cli.main(["create-client", "--slug", "bad slug", "--name", "x", "--timezone", "UTC"]) == 2
    assert cli.main(["create-client", "--slug", "x", "--name", "x", "--timezone", "Mars/Base"]) == 2
    args = ["create-admin", "--email", "Owner@Example.test", "--client", "acme"]
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert cli.main(args) == 1 and db.scalar(select(User.id)) is None
    monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
    assert cli.main(args) == 0
    u = db.execute(select(User)).scalar_one()
    assert u.email == "owner@example.test" and verify_password(pw, u.password_hash)
    monkeypatch.setattr("sys.stdin", io.StringIO("another long passphrase\n"))
    assert cli.main(args) == 0                                      # repeat: password unchanged, no duplicate access
    db.expire_all()
    assert verify_password(pw, db.execute(select(User)).scalar_one().password_hash)
    assert db.execute(select(Membership.role)).scalars().all() == ["admin"]
    assert pw not in capsys.readouterr().out


def test_first_admin_comes_from_settings_only_while_there_is_no_user(db, monkeypatch, capsys):
    from flipos_instagram.platform_start import first_admin
    assert first_admin() == 0 and db.scalar(select(User.id)) is None          # nothing set: nothing created
    pw = "a long first passphrase"
    for k, v in {"ADMIN_EMAIL": "Owner@Example.test", "ADMIN_PASSWORD": pw, "CLIENT_NAME": "Acme & Co",
                 "CLIENT_TIMEZONE": "Asia/Kolkata"}.items():
        monkeypatch.setenv(f"FIRST_{k}", v)
    assert first_admin() == 0
    monkeypatch.setenv("FIRST_ADMIN_EMAIL", "second@example.test")
    monkeypatch.setenv("FIRST_ADMIN_PASSWORD", "another long passphrase")
    assert first_admin() == 0
    db.expire_all()
    u = db.execute(select(User)).scalar_one()                                 # still only the first one
    assert u.email == "owner@example.test" and verify_password(pw, u.password_hash)
    assert db.execute(select(Membership.role)).scalars().all() == ["admin"]
    assert pw not in capsys.readouterr().out


def test_railway_bucket_needs_no_account_id_and_puts_the_bucket_in_the_host():
    from flipos_instagram.media.storage import R2Storage
    railway = {**PROD, **R2, "R2_ACCOUNT_ID": "", "R2_ENDPOINT": "https://t3.storageapi.dev"}
    assert Settings(DATABASE_URL="x", SESSION_SECRET="s" * 32, **railway).r2_problems() == []
    other = Settings(DATABASE_URL="x", SESSION_SECRET="s" * 32, **{**railway, "R2_ENDPOINT": "https://evil.example"})
    assert any("R2_ENDPOINT must be" in p for p in other.r2_problems())
    st = R2Storage(account_id="", access_key_id="a", secret_access_key="b", bucket="media-x",
                   endpoint="https://t3.storageapi.dev")
    key = "staging/00000000-0000-0000-0000-000000000001/00000000-0000-0000-0000-000000000002"
    url = st.object_url(key)
    signed = st.client.generate_presigned_url("get_object", Params={"Bucket": "media-x", "Key": key})
    assert url == signed.split("?", 1)[0] == f"https://media-x.t3.storageapi.dev/{key}"
