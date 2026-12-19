"""Unit tests: token encryption, adapter response mapping with mocked transport, egress allowlist."""

from __future__ import annotations

import httpx
import pytest

from flipos_instagram.domain.permissions import role_allows
from flipos_instagram.providers.base import ProviderError
from flipos_instagram.providers.simulated import AllowlistTransport, EgressBlocked, SimulatedFacebookLoginAdapter
from flipos_instagram.services.crypto import (
    TokenDecryptError,
    TokenKeyUnavailable,
    aad_for,
    new_key_material,
    parse_key_ring,
)

SESSION = "s" * 64


def test_encrypt_decrypt_rotation_and_aad_binding():
    k1, k2 = new_key_material(), new_key_material()
    old = parse_key_ring(f"k1:{k1}", "k1", SESSION)
    env = old.encrypt("tok-123", aad_for("credential:user", "c1", "r1"))
    assert env.startswith("v1.k1.") and "tok-123" not in env
    rotated = parse_key_ring(f"k2:{k2},k1:{k1}", "k2", SESSION)
    assert rotated.decrypt(env, aad_for("credential:user", "c1", "r1")) == "tok-123"  # old record readable
    assert rotated.encrypt("x", "a").startswith("v1.k2.")
    with pytest.raises(TokenDecryptError):  # copied into another row/tenant: refuses to decrypt
        rotated.decrypt(env, aad_for("credential:user", "c2", "r1"))
    with pytest.raises(TokenKeyUnavailable, match="needs key 'k1'"):
        parse_key_ring(f"k2:{k2}", "k2", SESSION).decrypt(env, aad_for("credential:user", "c1", "r1"))


@pytest.mark.parametrize(("raw", "active", "match"), [
    (None, "k1", "not set"),
    ("k1:" + "A" * 12, "k1", "32 bytes"),
    ("bad id:" + "A" * 43, "k1", "look like"),
    (f"k1:{'A' * 43}", None, "ACTIVE_KEY is not set"),
    (f"k1:{'A' * 43}", "k9", "not configured"),
    (f"k1:{SESSION}", "k1", "SESSION_SECRET"),
])
def test_bad_key_configuration_is_unavailable_not_a_crash(raw, active, match):
    with pytest.raises(TokenKeyUnavailable, match=match):
        parse_key_ring(raw, active, SESSION)


def _adapter(handler) -> SimulatedFacebookLoginAdapter:
    http = httpx.Client(base_url="http://meta-sim:8020",
                        transport=AllowlistTransport(httpx.MockTransport(handler), "http://meta-sim:8020"))
    return SimulatedFacebookLoginAdapter(http=http, public_url="http://localhost:8020", client_id="c",
                                         client_secret="s")


@pytest.mark.parametrize(("response", "category"), [
    (httpx.Response(503, json={"error": {"type": "temporarily_unavailable"}}), "upstream_unavailable"),
    (httpx.Response(401, json={"error": {"type": "token_revoked"}}), "auth_revoked"),
    (httpx.Response(200, text="not json"), "malformed"),
    (httpx.Response(200, json={"data": "x", "paging": {}}), "malformed"),
    (httpx.Response(200, json={"data": [], "paging": {"next_cursor": 7}}), "malformed"),
])
def test_adapter_maps_provider_responses_to_safe_categories(response, category):
    a = _adapter(lambda req: response)
    with pytest.raises(ProviderError) as ei:
        a.list_candidates(user_token="t", cursor=None)
    assert ei.value.category == category
    assert "token_revoked" not in str(ei.value) and "not json" not in str(ei.value)


def test_adapter_timeout_and_tokens_never_in_urls():
    seen: list[httpx.Request] = []

    def handler(req):
        seen.append(req)
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(ProviderError) as ei:
        _adapter(handler).get_account(token="secret-tok", account_id="sim:1")
    assert ei.value.category == "timeout" and ei.value.temporary
    assert "secret-tok" not in str(seen[0].url) and seen[0].headers["authorization"] == "Bearer secret-tok"


def test_unknown_expiry_is_not_invented():
    a = _adapter(lambda req: httpx.Response(200, json={
        "access_token": "t", "user_id": "u", "granted_scopes": ["a"], "token_class": "user"}))
    g = a.exchange_code(code="c", code_verifier="v", redirect_uri="http://localhost:3000/api/instagram/callback")
    assert g.expires_at is None and g.data_access_expires_at is None and g.provider_user_id == "sim:u"


def test_egress_allowlist_blocks_other_hosts_before_any_socket():
    t = AllowlistTransport(httpx.MockTransport(lambda r: httpx.Response(200, json={})), "http://meta-sim:8020")
    with pytest.raises(EgressBlocked):
        t.handle_request(httpx.Request("GET", "https://graph.facebook.com/me"))
    with pytest.raises(EgressBlocked):
        t.handle_request(httpx.Request("GET", "http://meta-sim:9999/x"))
    assert t.handle_request(httpx.Request("GET", "http://meta-sim:8020/x")).status_code == 200
    a = _adapter(lambda r: httpx.Response(200, json={}))
    with pytest.raises(ProviderError) as ei:  # absolute foreign URL through the adapter's client
        a._call("GET", "https://graph.facebook.com/v1/me")
    assert ei.value.category == "config"


def test_connection_permissions_matrix():
    assert [r for r in ("viewer", "editor", "approver", "admin") if role_allows(r, "connection.read")] == \
        ["viewer", "editor", "approver", "admin"]
    assert [r for r in ("viewer", "editor", "approver", "admin") if role_allows(r, "connection.check")] == \
        ["editor", "admin"]
    assert [r for r in ("viewer", "editor", "approver", "admin") if role_allows(r, "connection.manage")] == ["admin"]


# --- log redaction keeps the record shape that uvicorn's access formatter needs (T2-07) ---
def test_redaction_keeps_uvicorn_access_log_working():
    import logging

    from uvicorn.logging import AccessFormatter

    from flipos_instagram.logredact import RedactingFilter

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/api/instagram/callback?code=SECRETCODE&state=SECRETSTATE", "1.1", 303), None)
    assert RedactingFilter().filter(record)
    line = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False).format(record)
    assert "SECRETCODE" not in line and "SECRETSTATE" not in line
    assert "code=[redacted]" in line and "303" in line


def test_redaction_of_plain_and_split_messages():
    import logging

    from flipos_instagram.logredact import RedactingFilter

    r = logging.LogRecord("flipos", logging.INFO, __file__, 1, "auth %s", ("Bearer abc.def",), None)
    RedactingFilter().filter(r)
    assert "abc.def" not in r.getMessage()
    r = logging.LogRecord("flipos", logging.INFO, __file__, 1, "url ?%s=%s", ("code", "XYZSECRET"), None)
    RedactingFilter().filter(r)
    assert "XYZSECRET" not in r.getMessage()
