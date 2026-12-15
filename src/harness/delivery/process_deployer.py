"""Runs each product version as its OWN OS process (localhost HTTP wrapper around app.handle), so old and new versions run
side by side for blue-green. The Registry decides which version gets traffic; this module only starts/stops/health-checks.
ASSUMPTIONS: product contract in contract.py; the wrapper serialises calls into product code (one at a time, correctness over
throughput); state dir is shared by all versions of a product (data survives upgrades). NOT done: CPU/memory limits, killing
orphan processes if the harness is hard-killed, OS-level isolation of product code."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from harness.core.db import Db
from harness.verification.independent_examiner import _clean_env

SERVER = r'''
import sys, json, os, signal, threading, importlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
repo, portfile = sys.argv[1], sys.argv[2]
sys.path.append(repo)
app = importlib.import_module("app")
LOCK = threading.Lock()
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        b = json.dumps(obj, default=str).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        self._send(200, {"status": "ok"}) if self.path == "/healthz" else self._send(404, {})
    def do_POST(self):
        if self.path != "/handle": return self._send(404, {})
        n = int(self.headers.get("Content-Length", 0))
        if n > 1000000: return self._send(413, {"status": "rejected"})
        try: payload = json.loads(self.rfile.read(n))
        except ValueError: return self._send(400, {"status": "rejected", "body": {"reason": "bad json"}})
        try:
            with LOCK: reply = app.handle(payload)
        except Exception as e:
            return self._send(500, {"error": type(e).__name__})
        self._send(200, reply)
srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
signal.signal(signal.SIGTERM, lambda *a: threading.Thread(target=srv.shutdown).start())
tmp = portfile + ".tmp"; open(tmp, "w").write(str(srv.server_address[1])); os.replace(tmp, portfile)
srv.serve_forever()
'''


class DeployError(Exception):
    pass


@dataclass
class _Proc:
    popen: subprocess.Popen
    port: int
    snapshot: Path
    inflight: int = 0


@dataclass
class ProcessDeployer:
    workdir: str
    python: str = sys.executable
    startup_timeout: float = 20.0
    request_timeout: float = 10.0
    drain_seconds: float = 5.0
    procs: dict = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def __post_init__(self):
        self.root = Path(self.workdir)
        (self.root / "runtime").mkdir(parents=True, exist_ok=True)
        (self.root / "runtime" / "server.py").write_text(SERVER)

    # ---- paths ----
    def _snap(self, product, version): return self.root / "releases" / product / version
    def _state(self, product): return self.root / "state" / product

    # ---- lifecycle ----
    def _start(self, product: str, version: str, snap: Path) -> _Proc:
        self._state(product).mkdir(parents=True, exist_ok=True)
        (self.root / "logs").mkdir(exist_ok=True)
        portfile = self.root / "runtime" / f"{product}-{version}.port"
        portfile.unlink(missing_ok=True)
        log = open(self.root / "logs" / f"{product}-{version}.log", "ab")
        env = {**_clean_env(), "PRODUCT_STATE_DIR": str(self._state(product).resolve()), "PYTHONDONTWRITEBYTECODE": "1"}
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        p = subprocess.Popen([self.python, "-I", str(self.root / "runtime" / "server.py"), str(snap.resolve()), str(portfile)],
                             cwd=snap, env=env, stdout=log, stderr=log, creationflags=flags)
        log.close()
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if p.poll() is not None:
                tail = (self.root / "logs" / f"{product}-{version}.log").read_text(errors="replace")[-400:]
                raise DeployError(f"{product} {version} exited during startup: {tail}")
            if portfile.exists():
                proc = _Proc(p, int(portfile.read_text()), snap)
                if self._ping(proc):
                    return proc
            time.sleep(0.05)
        self._kill(p)
        raise DeployError(f"{product} {version} not ready within {self.startup_timeout}s")

    def _ping(self, proc: _Proc) -> bool:
        try:
            return proc.popen.poll() is None and httpx.get(f"http://127.0.0.1:{proc.port}/healthz", timeout=2).status_code == 200
        except httpx.HTTPError:
            return False

    @staticmethod
    def _kill(p: subprocess.Popen):
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill(); p.wait(5)

    def __call__(self, product_id: str, version: str, repo_path: str):
        """Pipeline hook: snapshot the release, start it beside any running version, return (handler, health)."""
        self.stop(product_id, version)
        snap = self._snap(product_id, version)
        if snap.exists():
            shutil.rmtree(snap)
        shutil.copytree(repo_path, snap, ignore=shutil.ignore_patterns(".git", "__pycache__", "tests", "issues"))
        with self._lock:
            self.procs[(product_id, version)] = self._start(product_id, version, snap)
        return self._handler(product_id, version), self._health(product_id, version)

    def _ensure(self, key) -> _Proc:
        with self._lock:
            proc = self.procs.get(key)
            if proc is None:
                raise DeployError(f"{key} not deployed")
            if proc.popen.poll() is not None:  # crashed: restart once from the immutable snapshot
                proc = self.procs[key] = self._start(key[0], key[1], proc.snapshot)
            return proc

    def _handler(self, product, version):
        key = (product, version)

        def handler(payload: dict) -> dict:
            proc = self._ensure(key)
            with self._lock:
                proc.inflight += 1
            try:
                r = httpx.post(f"http://127.0.0.1:{proc.port}/handle", json=payload, timeout=self.request_timeout)
                r.raise_for_status()
                return r.json()
            finally:
                with self._lock:
                    proc.inflight -= 1
        return handler

    def _health(self, product, version):
        def health() -> bool:
            with self._lock:
                proc = self.procs.get((product, version))
            return bool(proc) and self._ping(proc)
        return health

    def stop(self, product: str, version: str):
        with self._lock:
            proc = self.procs.pop((product, version), None)
        if proc:
            self._kill(proc.popen)

    def retire(self, product: str, keep: set[str]):
        """Stop versions not in `keep` after in-flight requests drain (bounded), so a switch never cuts a request."""
        with self._lock:
            old = [(k, p) for k, p in self.procs.items() if k[0] == product and k[1] not in keep]
        for key, proc in old:
            deadline = time.monotonic() + self.drain_seconds
            while time.monotonic() < deadline and proc.inflight > 0:
                time.sleep(0.02)
            with self._lock:
                if self.procs.get(key) is proc:
                    del self.procs[key]
            self._kill(proc.popen)

    def recover(self, registry, db: Db):
        """After a harness restart: relaunch the active and previous versions from their snapshots and re-register handlers."""
        with db.lock:
            rows = db.conn.execute("SELECT product_id, active_version, previous_version FROM products").fetchall()
        for product, active, prev in rows:
            for v in (active, prev):
                snap = self._snap(product, v) if v else None
                if snap and snap.exists() and (product, v) not in self.procs:
                    with self._lock:
                        self.procs[(product, v)] = self._start(product, v, snap)
                    registry.register(product, v, self._handler(product, v), self._health(product, v))

    def shutdown(self):
        with self._lock:
            procs, self.procs = list(self.procs.values()), {}
        for p in procs:
            self._kill(p.popen)
