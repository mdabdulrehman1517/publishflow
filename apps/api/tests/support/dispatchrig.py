"""Prompt 5 LIVE rig: a private Redis server, real Celery worker processes and real sweep/relay/watchdog
processes, all against this session's isolated test database, using real PostgreSQL time.

Isolation: Redis is a fresh ``redis-server`` child bound to 127.0.0.1 on a random port with its own random
password, no persistence and its own temp dir; every key carries a per-test prefix and queue name. It is
never the Compose Redis and never the developer's database. Every process started here is killed in
``stop()`` (pytest finalizer), and its log is kept for the hang watchdog's report.
Test support only; never imported by production code.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from tests.support import hangwatch


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Proc:
    name: str
    popen: subprocess.Popen
    log: Path

    def alive(self) -> bool:
        return self.popen.poll() is None

    def tail(self, n: int = 30) -> list[str]:
        try:
            return self.log.read_text(errors="replace").splitlines()[-n:]
        except OSError:
            return []


@dataclass
class LiveRig:
    tmp: Path
    redis_port: int
    redis_password: str
    prefix: str
    queue: str
    fault_file: Path
    env_overrides: dict
    procs: list[Proc] = field(default_factory=list)
    redis: Proc | None = None

    # ------------------------------------------------------------------ environment for child processes
    def env(self) -> dict:
        e = dict(os.environ)
        e.update({
            "DISPATCH_ENABLED": "true",
            "INSTAGRAM_PROVIDER_MODE": "simulated",
            "DISPATCH_BROKER_URL": f"redis://:{self.redis_password}@127.0.0.1:{self.redis_port}/0",
            "DISPATCH_BROKER_PREFIX": self.prefix,
            "DISPATCH_QUEUE": self.queue,
            "DISPATCH_FAULT_INJECTION": "true",
            "DISPATCH_FAULT_FILE": str(self.fault_file),
            "PYTHONUNBUFFERED": "1",
        })
        e.update({k: str(v) for k, v in self.env_overrides.items()})
        e.pop("FLIPOS_TEST_TIMEOUT", None)
        return e

    # ------------------------------------------------------------------------------------------ Redis
    def start_redis(self) -> Proc:
        log = self.tmp / f"redis-{len(self.procs)}.log"
        conf = (f"port {self.redis_port}\nbind 127.0.0.1\nrequirepass {self.redis_password}\nsave \"\"\n"
                f"appendonly no\ndir {self.tmp}\nprotected-mode yes\nmaxmemory 64mb\n")
        p = subprocess.Popen(["redis-server", "-"], stdin=subprocess.PIPE, stdout=open(log, "wb"),  # noqa: SIM115
                             stderr=subprocess.STDOUT, start_new_session=True)
        p.stdin.write(conf.encode())
        p.stdin.close()
        self.redis = Proc("redis", p, log)
        self.procs.append(self.redis)
        self.wait_redis()
        return self.redis

    def wait_redis(self, timeout: float = 15) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                with socket.create_connection(("127.0.0.1", self.redis_port), timeout=1) as s:
                    s.sendall(f"AUTH {self.redis_password}\r\nPING\r\n".encode())
                    if b"PONG" in s.recv(100):
                        return
            except OSError:
                pass
            time.sleep(0.1)
        raise RuntimeError("private test Redis did not start")

    def stop_redis(self) -> None:
        assert self.redis is not None
        self.redis.popen.kill()           # a hard stop: everything in Redis is gone (no persistence)
        self.redis.popen.wait(10)

    def redis_keys(self) -> list[str]:
        with socket.create_connection(("127.0.0.1", self.redis_port), timeout=2) as s:
            s.sendall(f"AUTH {self.redis_password}\r\nKEYS *\r\n".encode())
            time.sleep(0.2)
            data = s.recv(65536).decode(errors="replace")
        return [ln for ln in data.split("\r\n") if ln and not ln.startswith(("*", "$", "+", "-", ":"))]

    # ------------------------------------------------------------------------------- app processes
    def start(self, name: str, *args: str) -> Proc:
        log = self.tmp / f"{name}-{len(self.procs)}.log"
        p = subprocess.Popen([sys.executable, "-m", "flipos_instagram.cli", *args], env=self.env(),
                             stdout=open(log, "wb"), stderr=subprocess.STDOUT,  # noqa: SIM115
                             start_new_session=True)
        proc = Proc(name, p, log)
        self.procs.append(proc)
        return proc

    def start_loops(self) -> dict[str, Proc]:
        return {r: self.start(r, "dispatch-loop", "--role", r) for r in ("sweep", "relay", "watchdog")}

    def start_worker(self, name: str = "worker") -> Proc:
        return self.start(name, "dispatch-worker", "--pool", "solo", "--concurrency", "1")

    def kill(self, proc: Proc) -> None:
        """SIGKILL: no cleanup, no ack, no graceful shutdown."""
        os.killpg(proc.popen.pid, signal.SIGKILL)
        proc.popen.wait(10)

    def faults(self, rules: list[dict]) -> None:
        self.fault_file.write_text(json.dumps({"rules": rules}))

    def stop(self) -> None:
        for p in self.procs:
            if p.alive():
                try:
                    os.killpg(p.popen.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    p.popen.wait(10)
                except subprocess.TimeoutExpired:
                    pass
        if _report in hangwatch.EXTRA_REPORTERS and _CURRENT.get("rig") is self:
            hangwatch.EXTRA_REPORTERS.remove(_report)

    def logs(self) -> str:
        return "\n".join(f"--- {p.name} (pid {p.popen.pid}, rc={p.popen.poll()})\n" + "\n".join(p.tail(40))
                         for p in self.procs)


_CURRENT: dict = {}


def _report() -> list[str]:
    rig = _CURRENT.get("rig")
    if rig is None:
        return []
    out = ["live dispatch rig processes:"]
    for p in rig.procs:
        out.append(f"  {p.name} pid={p.popen.pid} alive={p.alive()} rc={p.popen.poll()}")
        out += [f"    | {ln}" for ln in p.tail(15)]
    return out


def make(**env_overrides) -> LiveRig:
    tmp = Path(tempfile.mkdtemp(prefix="flipos-live-dispatch-"))
    tag = uuid.uuid4().hex[:10]
    fault = tmp / "faults.json"
    fault.write_text(json.dumps({"rules": []}))
    defaults = {
        "DISPATCH_SWEEP_INTERVAL": 0.3, "DISPATCH_RELAY_INTERVAL": 0.2, "DISPATCH_WATCHDOG_INTERVAL": 0.5,
        "DISPATCH_LEASE_SECONDS": 5, "DISPATCH_RELAY_LEASE_SECONDS": 3, "DISPATCH_DELIVERY_DEADLINE_SECONDS": 4,
        "DISPATCH_BACKOFF_BASE_SECONDS": 0.5, "DISPATCH_BACKOFF_MAX_SECONDS": 2,
        "DISPATCH_PREPARE_LEAD_IMAGE": 3, "DISPATCH_HEALTH_INTERVAL": 3600,
    }
    defaults.update(env_overrides)
    rig = LiveRig(tmp=tmp, redis_port=_free_port(), redis_password=secrets.token_hex(16),
                  prefix=f"flipos:test:{tag}:", queue=f"flipos.test.{tag}", fault_file=fault,
                  env_overrides=defaults)
    _CURRENT["rig"] = rig
    if _report not in hangwatch.EXTRA_REPORTERS:
        hangwatch.EXTRA_REPORTERS.append(_report)
    return rig


def wait_for(pred, timeout: float, rig: LiveRig | None = None, step: float = 0.25, what: str = "condition"):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = pred()
        if last:
            return last
        time.sleep(step)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}; last={last!r}\n"
                         + (rig.logs() if rig else ""))
