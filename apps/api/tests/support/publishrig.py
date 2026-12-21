"""Prompt 6 LIVE rig: the Prompt 5 rig (private Redis, real Celery workers, real sweep/relay/watchdog) plus
two more REAL processes on loopback:

* the API (uvicorn) that serves scoped, signed internal media delivery, and
* the LOCAL simulator (uvicorn ``meta_sim.app``) with its durable ledger file, which fetches and hashes
  the media over real HTTP and answers the publishing endpoints.

The browser-side connect flow is driven over real HTTP against that simulator process, so the grant the
workers use lives in the simulator process itself. Everything binds 127.0.0.1 on random ports with a
per-test temp dir; nothing here can reach Meta, Compose services or the developer database.
Test support only; never imported by production code.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import httpx

from flipos_instagram.providers import registry
from flipos_instagram.providers.simulated import SimulatedFacebookLoginAdapter
from flipos_instagram.settings import get_settings
from tests.support import dispatchrig
from tests.support.dispatchrig import LiveRig, Proc, _free_port
from tests.support.simflow import SIM_PUBLIC, Harness

DEVTOOLS = Path(__file__).resolve().parents[2] / "devtools"


class PublishRig:
    def __init__(self, **env):
        self.api_port, self.sim_port = _free_port(), _free_port()
        self.api_origin = f"http://127.0.0.1:{self.api_port}"
        self.sim_origin = f"http://127.0.0.1:{self.sim_port}"
        defaults = {
            "PUBLISH_SIMULATION_ENABLED": "true",
            "MEDIA_INTERNAL_BASE_URL": self.api_origin,
            "SIM_INTERNAL_URL": self.sim_origin,
            "PUBLISH_POLL_INTERVAL_SECONDS": 0.5, "PUBLISH_RECONCILE_INTERVAL_SECONDS": 1,
            "PUBLISH_QUOTA_DEFER_SECONDS": 1, "PUBLISH_QUOTA_MAX_AGE_SECONDS": 30,
            "DISPATCH_PREPARE_LEAD_VIDEO": 6, "DISPATCH_PREPARE_LEAD_CAROUSEL": 6, "DISPATCH_PREPARE_LEAD_IMAGE": 4,
        }
        defaults.update(env)
        self.base: LiveRig = dispatchrig.make(**defaults)
        self.ledger_file = self.base.tmp / "sim-ledger.json"
        self.api: Proc | None = None
        self.sim: Proc | None = None
        self.http = httpx.Client(base_url=self.sim_origin, timeout=10)

    # ------------------------------------------------------------------------------- processes
    def _spawn(self, name: str, args: list[str], extra: dict) -> Proc:
        log = self.base.tmp / f"{name}-{len(self.base.procs)}.log"
        env = self.base.env()
        env.update({k: str(v) for k, v in extra.items()})
        p = subprocess.Popen([sys.executable, *args], env=env, stdout=open(log, "wb"),  # noqa: SIM115
                             stderr=subprocess.STDOUT, start_new_session=True)
        proc = Proc(name, p, log)
        self.base.procs.append(proc)
        return proc

    def _wait_http(self, url: str, proc: Proc, timeout: float = 60) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not proc.alive():
                raise RuntimeError(f"{proc.name} exited: {proc.tail(20)}")
            try:
                if httpx.get(url, timeout=1).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise RuntimeError(f"{proc.name} not ready: {proc.tail(20)}")

    def start_api(self) -> Proc:
        self.api = self._spawn("api", ["-m", "uvicorn", "flipos_instagram.main:app", "--host", "127.0.0.1",
                                       "--port", str(self.api_port), "--no-access-log"], {})
        self._wait_http(self.api_origin + "/health/live", self.api)
        return self.api

    def start_sim(self) -> Proc:
        self.sim = self._spawn("meta-sim", ["-m", "uvicorn", "meta_sim.app:app", "--app-dir", str(DEVTOOLS),
                                            "--host", "127.0.0.1", "--port", str(self.sim_port)],
                               {"SIM_STATE_FILE": self.ledger_file, "SIM_MEDIA_ORIGIN": self.api_origin,
                                "SIM_ADMIN_CONTROLS": "true", "SIM_VIDEO_PROCESSING_SECONDS": 2,
                                "SIM_IMAGE_PROCESSING_SECONDS": 0})
        self._wait_http(self.sim_origin + "/sim/admin/publish/ledger", self.sim)
        return self.sim

    def harness(self) -> Harness:
        """A connect-flow harness whose 'browser' and server-side calls reach the REAL simulator process."""
        s = get_settings()
        adapter = SimulatedFacebookLoginAdapter(http=self.http, public_url=SIM_PUBLIC, client_id=s.sim_client_id,
                                                client_secret=s.sim_client_secret.get_secret_value())
        registry.set_adapter_override(adapter)
        return Harness(state=None, http=self.http, adapter=adapter)

    def stop(self) -> None:
        registry.set_adapter_override(None)
        self.http.close()
        self.base.stop()

    # -------------------------------------------------------------- the simulator's own ledger
    def ledger(self) -> dict:
        r = self.http.get("/sim/admin/publish/ledger")
        assert r.status_code == 200, r.text
        return r.json()

    def counts(self) -> dict:
        c = self.ledger()["counters"]
        return {"publish_requests": c["requests"]["publish"], "accepted": c["publish_writes_accepted"],
                "committed": c["publications_committed"], "create_requests": c["requests"]["create"],
                "containers": c["containers_created"], "status_reads": c["requests"]["status"],
                "fetches": c["media_fetches"], "fetch_failures": c["media_fetch_failures"]}

    def sim_faults(self, *rules: dict) -> None:
        r = self.http.post("/sim/admin/publish/faults", json={"rules": list(rules)})
        assert r.status_code == 200, r.text

    def logs_text(self) -> str:
        return "\n".join(p.log.read_text(errors="replace") for p in self.base.procs)
