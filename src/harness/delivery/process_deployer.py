"""Runs each product version as its own OS process (localhost HTTP wrapper around app.handle), so old and new versions
run side by side for blue-green. The Registry decides which version gets traffic; this module starts, stops, and health-checks.

The child environment is an allowlist. A Python audit hook is installed after the listening port is published and before
product code is imported, so the product cannot plant that port file or write the snapshot. On Windows the child is in a
job object (memory, process count, CPU rate, kill when the handle closes) when the OS accepts the assignment. POSIX uses
rlimits. None of that is a separate user, a filesystem mount, or a network namespace. The product may open sockets,
because a live product has to call the world. The server is single-threaded: Linux counts every thread of the user
toward ``RLIMIT_NPROC``, and a thread per request made ``/healthz`` fail once that user already had 16 threads.
See sandbox.GUARANTEES.

ASSUMPTIONS: product contract in contract.py; one call into product code at a time; one state dir per product, shared
by versions. A recorded child whose creation time still matches is killed on the next start. Closing the job handle is
what kills it if the harness process itself dies; that path is tested by closing the handle.
"""
import atexit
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
from harness.delivery.sandbox import AUDIT_HOOK, Limits, Spawned, child_env, process_started_at, python_read_roots, spawn, terminate_pid

MAX_REQUEST_BYTES = 1_000_000

_SERVER_BODY = r'''
import sys
sys.dont_write_bytecode = True
import json, os, signal, importlib
from http.server import BaseHTTPRequestHandler, HTTPServer
repo, portfile = sys.argv[1], sys.argv[2]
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
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n < 0 or n > __MAX_BODY__:
            self.close_connection = True
            return self._send(413, {"status": "rejected"})
        try: payload = json.loads(self.rfile.read(n))
        except ValueError: return self._send(400, {"status": "rejected", "body": {"reason": "bad json"}})
        try:
            reply = app.handle(payload)
        except Exception as e:
            return self._send(500, {"error": type(e).__name__})
        self._send(200, reply)
# Bind and publish the port before the hook and before importing the product, so product code cannot plant the port file.
# One request at a time: a new thread per request cannot be created once RLIMIT_NPROC is already used by this user.
def _stop(signum, frame):
    raise SystemExit(0)
srv = HTTPServer(("127.0.0.1", 0), H)
tmp = portfile + ".tmp"; open(tmp, "w").write(str(srv.server_address[1])); os.replace(tmp, portfile)
install_audit_hook()
sys.path.append(repo)
app = importlib.import_module("app")
signal.signal(signal.SIGTERM, _stop)
srv.serve_forever()
'''

SERVER = (AUDIT_HOOK + _SERVER_BODY).replace("__MAX_BODY__", str(MAX_REQUEST_BYTES))

_LIVE: list = []


def _shutdown_all():
    for deployer in list(_LIVE):
        try:
            deployer.shutdown()
        except Exception:
            pass


atexit.register(_shutdown_all)


class DeployError(Exception):
    pass


@dataclass
class _Proc:
    popen: subprocess.Popen
    port: int
    snapshot: Path
    job: object | None = None
    limits: dict = field(default_factory=dict)
    created: int | None = None
    inflight: int = 0

    def close_job(self):
        job, self.job = self.job, None
        if job is not None:
            job.close()


@dataclass
class ProcessDeployer:
    workdir: str
    python: str = sys.executable
    startup_timeout: float = 20.0
    request_timeout: float = 45.0   # a ticket takes several world round trips; the relay allows 60 s per delivery
    drain_seconds: float = 5.0
    max_processes: int = 8
    memory_bytes: int = 512 * 1024 * 1024
    procs: dict = field(default_factory=dict)
    worlds: dict = field(default_factory=dict)  # product_id -> {mcp_url, app_token}; never logged
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def __post_init__(self):
        self.root = Path(self.workdir)
        (self.root / "runtime" / "ports").mkdir(parents=True, exist_ok=True)
        (self.root / "runtime" / "server.py").write_text(SERVER, encoding="utf-8")
        self._reap()
        _LIVE.append(self)

    # ---- paths ----
    def _snap(self, product, version): return self.root / "releases" / product / version
    def _state(self, product): return self.root / "state" / product
    def _pidfile(self): return self.root / "runtime" / "processes.json"

    def _load_pids(self):
        f = self._pidfile()
        if not f.exists():
            return []
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save_pids(self, rows):
        path = self._pidfile()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rows), encoding="utf-8")
        os.replace(tmp, path)

    def _remember(self, spawned: Spawned, product, version):
        with self._lock:
            rows = [r for r in self._load_pids() if r.get("pid") != spawned.popen.pid]
            rows.append({"pid": spawned.popen.pid, "created": spawned.created, "product": product, "version": version})
            self._save_pids(rows)

    def _forget(self, pid: int):
        with self._lock:
            self._save_pids([r for r in self._load_pids() if r.get("pid") != pid])

    def _reap(self):
        """Kill children this workdir recorded, and only when the creation time still matches (pid reuse is left alone)."""
        for row in self._load_pids():
            pid, created = row.get("pid"), row.get("created")
            if not isinstance(pid, int) or created is None:
                continue
            if process_started_at(pid) == created:
                terminate_pid(pid)
        self._save_pids([])

    # ---- lifecycle ----
    def _start(self, product: str, version: str, snap: Path) -> _Proc:
        state = self._state(product).resolve()
        tmp = state / "tmp"
        state.mkdir(parents=True, exist_ok=True)
        tmp.mkdir(exist_ok=True)
        (self.root / "logs").mkdir(exist_ok=True)
        portfile = self.root / "runtime" / "ports" / f"{product}-{version}.port"
        portfile.unlink(missing_ok=True)
        log = open(self.root / "logs" / f"{product}-{version}.log", "ab")
        env = child_env(
            read=[snap.resolve(), *python_read_roots()], write=[state], network=True, temp=tmp, state_dir=state,
        )
        creds = self.worlds.get(product) or {}
        if creds.get("mcp_url") and creds.get("app_token"):
            env["WORLD_MCP_URL"] = creds["mcp_url"]
            env["WORLD_APP_TOKEN"] = creds["app_token"]
        limits = Limits(memory_bytes=self.memory_bytes, max_processes=self.max_processes, cpu_percent=50)
        try:
            spawned = spawn(
                [self.python, "-I", str(self.root / "runtime" / "server.py"), str(snap.resolve()), str(portfile)],
                cwd=str(snap), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, limits=limits,
            )
        finally:
            log.close()
        self._remember(spawned, product, version)
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if spawned.popen.poll() is not None:
                tail = (self.root / "logs" / f"{product}-{version}.log").read_text(errors="replace")[-400:]
                self._stop_spawned(spawned)
                raise DeployError(f"{product} {version} exited during startup: {tail}")
            if portfile.exists() and spawned.popen.poll() is None:
                try:
                    port = int(portfile.read_text())
                except (OSError, ValueError):
                    port = None
                if port is not None and self._ping(_Proc(spawned.popen, port, snap)):
                    proc = _Proc(spawned.popen, port, snap, spawned.job, spawned.limits, spawned.created)
                    spawned.job = None
                    return proc
            time.sleep(0.05)
        self._stop_spawned(spawned)
        raise DeployError(f"{product} {version} not ready within {self.startup_timeout}s")

    def _ping(self, proc: _Proc) -> bool:
        try:
            return proc.popen.poll() is None and httpx.get(f"http://127.0.0.1:{proc.port}/healthz", timeout=2).status_code == 200
        except httpx.HTTPError:
            return False

    def _stop_spawned(self, spawned: Spawned):
        self._kill_popen(spawned.popen)
        spawned.close_job()
        self._forget(spawned.popen.pid)

    def _kill_popen(self, p: subprocess.Popen):
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(5)

    def _kill(self, proc: _Proc):
        self._kill_popen(proc.popen)
        proc.close_job()
        self._forget(proc.popen.pid)

    def bind_world(self, product_id: str, world: dict):
        """Give the live product the order's app token only. The factory token stays in the harness."""
        url, token = (world or {}).get("mcp_url"), (world or {}).get("app_token")
        if isinstance(url, str) and url and isinstance(token, str) and token:
            self.worlds[product_id] = {"mcp_url": url, "app_token": token}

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
                proc.close_job()
                self._forget(proc.popen.pid)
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
            except httpx.TimeoutException:
                self._kill(proc)
                raise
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
            self._kill(proc)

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
            self._kill(proc)

    def recover(self, registry, db: Db):
        """After a harness restart: relaunch the active and previous versions from their snapshots and re-register handlers."""
        with db.lock:
            rows = db.conn.execute("SELECT product_id, active_version, previous_version FROM products").fetchall()
            orders = db.conn.execute("SELECT payload FROM orders ORDER BY created_at, rowid").fetchall()
        for (payload,) in orders:
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            pid = data.get("product_id") or (f"prod-{data['order_id']}" if data.get("order_id") else "")
            if pid:
                self.bind_world(pid, data.get("world") or {})
        for product, active, prev in rows:
            for v in (active, prev):
                snap = self._snap(product, v) if v else None
                if snap and snap.exists() and (product, v) not in self.procs:
                    with self._lock:
                        self.procs[(product, v)] = self._start(product, v, snap)
                    registry.register(product, v, self._handler(product, v), self._health(product, v))

    def shutdown(self):
        try:
            _LIVE.remove(self)
        except ValueError:
            pass
        with self._lock:
            procs, self.procs = list(self.procs.values()), {}
        for p in procs:
            self._kill(p)
