"""Drives the real connect flow against the in-process LOCAL simulator, the way a browser would:
API start -> simulator consent page -> form decision -> 303 to the registered callback -> API callback.
Test support only; never imported by production code."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi.testclient import TestClient
from meta_sim.app import PEOPLE, SimState, create_app

from flipos_instagram.providers import registry
from flipos_instagram.providers.simulated import SimulatedFacebookLoginAdapter
from flipos_instagram.settings import get_settings

SIM_PUBLIC = "http://localhost:8020"
WEB = "http://localhost:3000"


@dataclass
class Harness:
    state: SimState
    http: TestClient
    adapter: SimulatedFacebookLoginAdapter

    def use(self, adapter) -> None:
        registry.set_adapter_override(adapter)

    def close(self) -> None:
        registry.set_adapter_override(None)
        self.http.close()

    # --- browser steps -----------------------------------------------------------------------
    def consent(self, authorize_url: str, *, person: str = "avery", scopes: list[str] | None = None,
                decision: str = "allow") -> str:
        """Open the consent page and submit it. Returns the callback URL the browser is sent to."""
        assert authorize_url.startswith(SIM_PUBLIC + "/dialog/oauth?"), "browser must go to the simulator origin"
        path = authorize_url[len(SIM_PUBLIC):]
        page = self.http.get(path)
        assert page.status_code == 200 and "SIMULATED provider" in page.text, page.text[:200]
        q = {k: v[0] for k, v in parse_qs(urlsplit(authorize_url).query).items()}
        granted = q["scope"].split(",") if scopes is None else scopes
        form = [(k, q[k]) for k in ("client_id", "redirect_uri", "state", "scope", "code_challenge",
                                    "code_challenge_method")]
        form += [("person", person), ("decision", decision)] + [("granted", s) for s in granted]
        r = self.http.post("/dialog/oauth/decide", content=urlencode(form), follow_redirects=False,
                           headers={"content-type": "application/x-www-form-urlencoded"})
        assert r.status_code == 303, r.text
        return r.headers["location"]


def make_harness(monkeypatch) -> Harness:
    s = get_settings()
    monkeypatch.setattr(s, "instagram_provider_mode", "simulated")
    monkeypatch.setenv("SIM_ADMIN_CONTROLS", "true")     # ledger/fault routes: test simulator only
    state = SimState()
    http = TestClient(create_app(state), base_url="http://meta-sim:8020")
    adapter = SimulatedFacebookLoginAdapter(http=http, public_url=SIM_PUBLIC, client_id=s.sim_client_id,
                                            client_secret=s.sim_client_secret.get_secret_value())
    registry.set_adapter_override(adapter)
    return Harness(state=state, http=http, adapter=adapter)


# --- API helpers ---------------------------------------------------------------------------------
def start(sess, client_id) -> dict:
    r = sess.client.post(f"/api/clients/{client_id}/instagram/connect", json={}, headers=sess.h())
    assert r.status_code == 200, r.text
    return r.json()


def callback(sess, callback_url: str):
    assert callback_url.startswith(WEB + "/api/instagram/callback?")
    return sess.client.get(callback_url[len(WEB):], follow_redirects=False)


def status(sess, client_id) -> dict:
    r = sess.client.get(f"/api/clients/{client_id}/instagram")
    assert r.status_code == 200, r.text
    return r.json()


def to_selection(sess, sim: Harness, client_id, person: str = "avery", **kw) -> dict:
    cb = sim.consent(start(sess, client_id)["authorize_url"], person=person, **kw)
    r = callback(sess, cb)
    assert r.status_code == 303 and r.headers["location"] == "/settings/instagram?result=choose", r.headers
    return status(sess, client_id)


def handle_for(st: dict, username: str) -> str:
    return next(c["handle"] for c in st["selection"]["candidates"] if c["username"] == username)


def select(sess, client_id, st: dict, username: str, confirm_replace: bool = False):
    return sess.client.post(
        f"/api/clients/{client_id}/instagram/attempts/{st['selection']['attempt_id']}/select",
        json={"handle": handle_for(st, username), "confirm_replace": confirm_replace}, headers=sess.h())


def connect(sess, sim: Harness, client_id, person: str = "avery", username: str = "acme_roastery_sim",
            confirm_replace: bool = False) -> dict:
    st = to_selection(sess, sim, client_id, person)
    r = select(sess, client_id, st, username, confirm_replace)
    assert r.status_code == 200, r.text
    return r.json()


__all__ = ["PEOPLE", "Harness", "callback", "connect", "handle_for", "make_harness", "select", "start",
           "status", "to_selection"]
