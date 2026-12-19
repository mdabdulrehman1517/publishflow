import pytest

COOKIE = "flipos_session"


def test_login_session_logout(world, make_client):
    c = make_client()
    r = c.post("/api/auth/login", json={"email": world.email("alice"), "password": world.password})
    assert r.status_code == 200
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=lax" in sc and "path=/" in sc
    body = r.json()
    assert body["mode"] == "local-only" and body["live_publishing_enabled"] is False
    assert [m["role"] for m in body["memberships"]] == ["admin"]
    assert "password" not in r.text

    s = c.get("/api/auth/session")
    assert s.status_code == 200 and s.json()["user"]["email"] == world.email("alice")

    # logout needs the CSRF token
    assert c.post("/api/auth/logout").status_code == 403
    assert c.post("/api/auth/logout", headers={"X-CSRF-Token": body["csrf_token"]}).status_code == 204
    assert c.get("/api/auth/session").status_code == 401


def test_bad_credentials_are_generic(world, make_client):
    c = make_client()
    a = c.post("/api/auth/login", json={"email": world.email("alice"), "password": "wrong-password-1"})
    b = c.post("/api/auth/login", json={"email": "nobody@example.test", "password": "wrong-password-1"})
    assert a.status_code == b.status_code == 401
    assert a.json()["error"]["code"] == b.json()["error"]["code"] == "invalid_credentials"
    assert a.json()["error"]["message"] == b.json()["error"]["message"]


def test_login_rate_limited(world, make_client):
    c = make_client()
    codes = [c.post("/api/auth/login", json={"email": world.email("alice"), "password": "x" * 12}).status_code
             for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]
    r = c.post("/api/auth/login", json={"email": world.email("alice"), "password": "x" * 12})
    assert r.headers["retry-after"].isdigit()


def test_csrf_and_origin_enforced_on_mutations(world, session_for):
    s = session_for(world.email("alice"), world.password)
    cid = str(world.clients["a"].id)
    url = f"/api/clients/{cid}/drafts"
    key = {"Idempotency-Key": "k1"}
    assert s.client.post(url, json={"caption": "x"}, headers=key).json()["error"]["code"] == "csrf_failed"
    bad = {**key, "X-CSRF-Token": "0" * 64}
    assert s.client.post(url, json={"caption": "x"}, headers=bad).status_code == 403
    evil = {**s.h("k2"), "Origin": "https://evil.example"}
    r = s.client.post(url, json={"caption": "x"}, headers=evil)
    assert r.status_code == 403 and r.json()["error"]["code"] == "origin_not_allowed"
    ok = {**s.h("k3"), "Origin": "http://localhost:3000"}
    assert s.client.post(url, json={"caption": "x"}, headers=ok).status_code == 201


def test_csrf_token_is_bound_to_the_session(world, session_for):
    a = session_for(world.email("alice"), world.password)
    b = session_for(world.email("bob"), world.password)
    r = a.client.post("/api/auth/select-client", json={"client_id": str(world.clients["a"].id)},
                      headers={"X-CSRF-Token": b.csrf})
    assert r.status_code == 403


def test_cors_allows_only_listed_origins(make_client):
    c = make_client()
    h = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-csrf-token"}
    ok = c.options("/api/auth/login", headers={**h, "Origin": "http://localhost:3000"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert ok.headers.get("access-control-allow-credentials") == "true"
    bad = c.options("/api/auth/login", headers={**h, "Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad.headers


@pytest.mark.parametrize("path", ["/api/auth/register", "/api/auth/signup", "/api/users", "/api/admin"])
def test_no_public_signup_or_admin(make_client, path):
    assert make_client().post(path, json={"email": "x@example.test", "password": "p" * 12}).status_code in (404, 405)


def test_select_client_is_membership_scoped(world, session_for):
    s = session_for(world.email("alice"), world.password)
    ok = s.client.post("/api/auth/select-client", json={"client_id": str(world.clients["a"].id)}, headers=s.h())
    assert ok.status_code == 200 and ok.json()["active_client_id"] == str(world.clients["a"].id)
    other = s.client.post("/api/auth/select-client", json={"client_id": str(world.clients["b"].id)}, headers=s.h())
    assert other.status_code == 404
    assert s.client.get("/api/auth/session").json()["active_client_id"] == str(world.clients["a"].id)


def test_errors_have_stable_shape_with_request_id(make_client):
    r = make_client().get("/api/auth/session", headers={"X-Request-ID": "trace-12345678"})
    e = r.json()["error"]
    assert r.status_code == 401 and e["code"] == "unauthenticated" and e["request_id"] == "trace-12345678"
    assert r.headers["x-request-id"] == "trace-12345678"


def test_validation_errors_carry_field_paths(world, session_for):
    s = session_for(world.email("alice"), world.password)
    r = s.client.post(f"/api/clients/{world.clients['a'].id}/drafts",
                      json={"caption": "x", "client_id": "other", "role": "admin"}, headers=s.h("k"))
    e = r.json()["error"]
    assert r.status_code == 422 and e["code"] == "validation_failed"
    assert {f["path"] for f in e["fields"]} >= {"body.client_id", "body.role"}
