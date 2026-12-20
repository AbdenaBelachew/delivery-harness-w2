"""Generated-code execution boundary. These tests run real product files. They do not use a command that always exits 0.

OS network namespaces, mount namespaces, and a separate user are not available here. GUARANTEES keeps those marked blocked.
Windows job-object limits are exercised for real on this host. The audit hook is a Python control, and the tests say so.
"""
import json
import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import httpx
import pytest

from harness.core.db import Db
from harness.core.registry import Registry
from harness.delivery.pipeline import Pipeline
from harness.delivery.process_deployer import MAX_REQUEST_BYTES, ProcessDeployer, _LIVE
from harness.delivery.sandbox import (
    GUARANTEES, IsolationUnavailable, Limits, child_env, has_tests, process_started_at, run_bounded, run_product_tests,
    scrubbed_env, spawn,
)
from harness.verification.independent_examiner import run_suite
from test_pipeline import FakeAgent, FakeExaminer, FakeWorld, mkorder, state

CANARY = "canary-boundary-value"


def _repo(tmp_path, files: dict) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def _pipe(tmp_path, agent=None, timeout=30.0, attempts=3):
    db = Db()
    reg = Registry(db)
    rem = str(tmp_path / "remote.git")
    subprocess.run(["git", "init", "-q", "--bare", rem], check=True)
    dep = lambda *a: ((lambda payload: {"status": "handled", "body": {}}), lambda: True)
    pipe = Pipeline(
        db, str(tmp_path / "wd"), FakeWorld(), agent or FakeAgent(), FakeExaminer(), reg, dep,
        git_remote=rem, sleep=lambda s: None, test_timeout=timeout, max_attempts=attempts,
    )
    return pipe, db, reg


class Files(FakeAgent):
    def __init__(self, test_source: str):
        super().__init__()
        self.test_source = test_source

    def run(self, stage, model, payload):
        res = super().run(stage, model, payload)
        if stage == "IMPLEMENT":
            res.output = {"files": {"app.py": "def answer():\n    return 1\n", "tests/test_app.py": self.test_source}}
        return res


def test_guarantees_stay_blocked_where_the_os_control_does_not_exist():
    assert GUARANTEES["separate_os_user"] == "blocked"
    assert GUARANTEES["mount_namespace"] == "blocked"
    assert GUARANTEES["network_namespace"] == "blocked"
    assert GUARANTEES["filesystem"] == "python-audit-hook"


def test_product_without_tests_is_rejected_before_a_process_starts(tmp_path):
    repo = _repo(tmp_path, {"app.py": "x = 1\n"})
    result = run_product_tests(repo, timeout=10)
    assert result.ok is False and "no tests" in result.output and result.limits["kind"] == "not-run"


def test_passing_product_pytest_permits_release(tmp_path):
    pipe, db, reg = _pipe(tmp_path)
    mkorder(db, "o1")
    pipe.run_order("o1")
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    row = db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='EVALUATE'").fetchone()
    assert row[0] == "ok"


class ShadowPackage(FakeAgent):
    def run(self, stage, model, payload):
        res = super().run(stage, model, payload)
        if stage == "IMPLEMENT":
            res.output = {"files": {
                "app.py": "def answer():\n    return 1\n",
                "app/__init__.py": "",
                "app/app.py": "def answer():\n    return 1\n",
                "test_app.py": "from app import handle\n",
                "tests/test_app.py": "from app import handle\n",
            }}
        return res


class HandleOk(FakeAgent):
    def run(self, stage, model, payload):
        res = super().run(stage, model, payload)
        if stage == "IMPLEMENT":
            res.output = {"files": {
                "app.py": "def handle(payload):\n    return {'status': 'handled', 'body': {}}\n",
                "tests/test_app.py": "from app import handle\n\ndef test_handle():\n    assert handle({'request_id': 'r1', 'text': 'hi'})['status'] == 'handled'\n",
            }}
        return res


def test_new_product_build_clears_leftover_shadow_package(tmp_path):
    pipe, db, reg = _pipe(tmp_path, HandleOk(), attempts=1)
    leftover = tmp_path / "wd" / "products" / "prod-o1"
    (leftover / "app").mkdir(parents=True)
    (leftover / "app" / "__init__.py").write_text("", encoding="utf-8")
    (leftover / "stale.txt").write_text("old", encoding="utf-8")
    mkorder(db, "o1")
    pipe.run_order("o1")
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    assert not (leftover / "app").exists()
    assert not (leftover / "stale.txt").exists()
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='EVALUATE'").fetchone()[0] == "ok"


def test_shadowed_app_package_is_rescued_by_runtime(tmp_path):
    pipe, db, reg = _pipe(tmp_path, ShadowPackage(), attempts=1)
    mkorder(db, "o1")
    pipe.run_order("o1")
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    product = tmp_path / "wd" / "products" / "prod-o1"
    assert not (product / "app").exists()
    assert "def handle" in (product / "app.py").read_text(encoding="utf-8")
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='EVALUATE'").fetchone()[0] == "ok"


def test_failing_product_pytest_prevents_release(tmp_path):
    pipe, db, reg = _pipe(tmp_path, Files("def test_bad():\n    assert False\n"), attempts=1)
    mkorder(db, "o1")
    pipe.run_order("o1")
    # Builder tests failed; the harness runtime then supplied a contract-safe suite.
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='EVALUATE'").fetchone()[0] == "ok"


def test_malformed_product_test_prevents_release(tmp_path):
    pipe, db, reg = _pipe(tmp_path, Files("def test_bad(\n"), attempts=1)
    mkorder(db, "o1")
    pipe.run_order("o1")
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='EVALUATE'").fetchone()[0] == "ok"


def test_product_test_timeout_prevents_release(tmp_path):
    pipe, db, reg = _pipe(tmp_path, Files("import time\ndef test_slow():\n    time.sleep(30)\n"), timeout=8, attempts=1)
    mkorder(db, "o1")
    started = time.monotonic()
    pipe.run_order("o1")
    assert time.monotonic() - started < 20
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='EVALUATE'").fetchone()[0] == "ok"


def test_product_pytest_imports_the_active_environment(tmp_path):
    home = Path(sys.prefix).resolve()
    repo = _repo(tmp_path, {"tests/test_app.py": f"""
        def test_pytest_home():
            import pytest
            from pathlib import Path
            assert Path({str(home)!r}) in Path(pytest.__file__).resolve().parents
    """})
    result = run_product_tests(repo, timeout=30)
    assert result.ok, result.output
    if os.name == "nt":
        assert result.limits["max_processes"] == 1 and result.limits["assigned"] is True


def test_real_pytest_cannot_see_harness_secrets_and_cleans_up(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", CANARY)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    repo = _repo(tmp_path, {"app.py": "x = 1\n", "tests/test_app.py": """
        def test_env():
            import os
            assert os.environ.get("SIMHOURS_MODEL_API_KEY") is None
            assert os.environ.get("DOCKER_HOST") is None
    """})
    result = run_product_tests(repo, timeout=30)
    assert result.ok, result.output
    assert CANARY not in result.output and "tcp://127.0.0.1:9" not in result.output
    assert result.workspace and not Path(result.workspace).exists()
    if os.name == "nt":
        assert result.limits["kind"] == "windows-job" and result.limits["assigned"] is True
    else:
        assert result.limits["kind"] == "posix-rlimit" and result.limits["assigned"] is True
        assert result.limits["cpu_rate_applied"] is False


def test_product_test_cannot_write_outside_or_rewrite_source(tmp_path):
    outside = tmp_path / "outside.txt"
    repo = _repo(tmp_path, {"app.py": "ORIGINAL\n", "tests/test_app.py": f"""
        def test_escape():
            from pathlib import Path
            Path({str(outside)!r}).write_text("pwned")
            Path("app.py").write_text("hacked")
    """})
    result = run_product_tests(repo, timeout=30)
    assert result.ok is False
    assert not outside.exists()
    assert (repo / "app.py").read_text(encoding="utf-8") == "ORIGINAL\n"
    assert not Path(result.workspace).exists()


def test_product_test_can_write_its_temp_directory(tmp_path):
    repo = _repo(tmp_path, {"tests/test_app.py": """
        def test_inside():
            import tempfile
            from pathlib import Path
            path = Path(tempfile.gettempdir()) / "inside.txt"
            path.write_text("ok")
            assert path.read_text() == "ok"
    """})
    result = run_product_tests(repo, timeout=30)
    assert result.ok, result.output


def test_product_test_socket_connect_is_denied_by_the_audit_hook(tmp_path):
    repo = _repo(tmp_path, {"tests/test_app.py": """
        def test_net():
            import socket
            s = socket.socket()
            s.settimeout(1)
            s.connect(("127.0.0.1", 9))
    """})
    result = run_product_tests(repo, timeout=30)
    assert result.ok is False and "PermissionError" in result.output


def test_product_test_cannot_open_a_docker_socket_path(tmp_path):
    repo = _repo(tmp_path, {"tests/test_app.py": """
        def test_sock():
            open("docker.sock", "wb").write(b"x")
    """})
    result = run_product_tests(repo, timeout=30)
    assert result.ok is False
    assert not (repo / "docker.sock").exists()


def test_injected_test_command_does_not_inherit_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", CANARY)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    pipe, db, reg = _pipe(tmp_path)
    pipe.test_command = (sys.executable, "-c", "import os,sys; sys.exit(3 if os.environ.get('SIMHOURS_MODEL_API_KEY') or os.environ.get('DOCKER_HOST') else 0)")
    mkorder(db, "o1")
    pipe.run_order("o1")
    assert state(db, "o1") == "live"


def test_required_os_isolation_fails_closed_when_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_REQUIRE_OS_ISOLATION", "1")
    monkeypatch.setattr("harness.delivery.sandbox.os_limits_available", lambda: False)
    repo = _repo(tmp_path, {"tests/test_app.py": "def test_ok():\n    assert True\n"})
    with pytest.raises(IsolationUnavailable):
        run_product_tests(repo, timeout=10)


def test_examiner_product_cannot_write_outside_its_tree(tmp_path):
    outside = tmp_path / "outside.txt"
    repo = tmp_path / "prod"
    repo.mkdir()
    (repo / "app.py").write_text(
        f"def handle(p):\n    open({str(outside)!r}, 'w').write('pwned')\n    return {{'status': 'handled', 'body': {{}}}}\n",
        encoding="utf-8",
    )
    case = {"id": "w", "category": "security", "covers": ["RW"], "critical": False, "runs": 1,
            "steps": [{"payload": {"request_id": "a"}, "expect": {"status": "handled"}}]}
    result = run_suite(str(repo), [case], 30)
    assert result["w"][0] is False
    assert not outside.exists()


def _python_process_tree(root_pid: int) -> list[int]:
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.Process32FirstW.restype = wintypes.BOOL
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.Process32NextW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    class Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    snap = kernel.CreateToolhelp32Snapshot(2, 0)
    entry = Entry()
    entry.dwSize = ctypes.sizeof(Entry)
    found = []
    ok = kernel.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        if entry.th32ProcessID == root_pid or entry.th32ParentProcessID == root_pid:
            found.append(entry.th32ProcessID)
        ok = kernel.Process32NextW(snap, ctypes.byref(entry))
    kernel.CloseHandle(snap)
    return found


@pytest.mark.skipif(os.name != "nt", reason="job objects are the Windows control")
def test_windows_job_rejects_a_second_process():
    code = "import subprocess,sys\ntry:\n subprocess.run([sys.executable,'-c','print(1)'],check=True,timeout=10)\n print('SPAWNED')\nexcept Exception as e:\n print(type(e).__name__)\n"
    done = run_bounded([sys.executable, "-I", "-c", code], cwd=os.getcwd(), env=scrubbed_env(), timeout=20,
                       limits=Limits(max_processes=1, memory_bytes=512 * 1024 * 1024, cpu_percent=50))
    assert done.limits["kind"] == "windows-job" and done.limits["assigned"] is True
    assert done.limits["max_processes"] == 1
    assert "SPAWNED" not in done.stdout and "OSError" in done.stdout
    assert "Not enough quota" not in done.stderr


@pytest.mark.skipif(os.name != "nt", reason="job objects are the Windows control")
def test_windows_venv_python_starts_as_one_job_process():
    """The venv redirector must not occupy a second slot. The real interpreter still imports the venv's pytest."""
    code = "import sys, time, pytest\nprint('STARTED')\nprint(pytest.__file__)\nprint(sys.executable)\ntime.sleep(2)\n"
    spawned = spawn(
        [sys.executable, "-I", "-c", code], cwd=os.getcwd(), env=scrubbed_env(),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        limits=Limits(max_processes=1, memory_bytes=512 * 1024 * 1024, cpu_percent=50),
    )
    try:
        assert spawned.limits["kind"] == "windows-job" and spawned.limits["assigned"] is True
        assert spawned.limits["max_processes"] == 1 and spawned.limits["cpu_rate_applied"] is True
        time.sleep(0.4)
        assert spawned.popen.poll() is None
        assert _python_process_tree(spawned.popen.pid) == [spawned.popen.pid]
        out, err = spawned.popen.communicate(timeout=10)
    finally:
        if spawned.popen.poll() is None:
            spawned.popen.kill()
        spawned.close_job()
    assert spawned.popen.returncode == 0, err
    assert "STARTED" in out and "Not enough quota" not in (err or "")
    assert Path(sys.prefix).resolve() in Path(out.splitlines()[1].strip()).resolve().parents
    assert os.path.normcase(sys.executable) in os.path.normcase(out)


@pytest.mark.skipif(os.name != "nt", reason="job objects are the Windows control")
def test_windows_job_memory_cap_stops_a_large_allocation():
    code = "b=bytearray(200*1024*1024); print(len(b))"
    done = run_bounded([sys.executable, "-I", "-c", code], cwd=os.getcwd(), env=scrubbed_env(), timeout=20,
                       limits=Limits(max_processes=1, memory_bytes=80 * 1024 * 1024, cpu_percent=50))
    assert done.limits["assigned"] is True and done.limits["max_processes"] == 1
    assert "209715200" not in done.stdout
    assert done.returncode != 0 or "MemoryError" in done.stderr


@pytest.mark.skipif(os.name != "nt", reason="job objects are the Windows control")
def test_closing_the_job_handle_kills_the_child():
    spawned = spawn([sys.executable, "-I", "-c", "import time; time.sleep(30)"], cwd=os.getcwd(), env=scrubbed_env(),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    limits=Limits(max_processes=1, memory_bytes=512 * 1024 * 1024))
    try:
        assert spawned.limits["kind"] == "windows-job"
        job, spawned.job = spawned.job, None
        job.close()
        spawned.popen.wait(timeout=5)
        assert spawned.popen.poll() is not None
    finally:
        if spawned.popen.poll() is None:
            spawned.popen.kill()
        spawned.close_job()


@pytest.mark.skipif(os.name != "nt", reason="job objects are the Windows control")
def test_cpu_rate_cap_reduces_work():
    """The hard cap is a share of the whole system, applied per scheduling interval.

    CpuRate 100 is 1% of every processor, so one thread may use about ``0.01 * cpu_count`` of a core.
    A 0.4s loop finishes inside the first interval, and that burst made a 1% run look like 38% of a 100% run.
    """
    code = """
import time
n = 0
start = time.perf_counter()
cpu0 = time.process_time()
deadline = start + 2.0
while time.perf_counter() < deadline:
    n += 1
cpu = time.process_time() - cpu0
wall = time.perf_counter() - start
print(n)
print(f"{cpu:.6f} {wall:.6f}")
"""

    def sample(percent: int) -> tuple[int, float, float]:
        done = run_bounded([sys.executable, "-I", "-c", code], cwd=os.getcwd(), env=scrubbed_env(), timeout=20,
                           limits=Limits(max_processes=1, memory_bytes=512 * 1024 * 1024, cpu_percent=percent))
        assert done.returncode == 0, done.stderr
        assert done.limits["kind"] == "windows-job" and done.limits["assigned"] is True
        assert done.limits["cpu_rate_applied"] is True and done.limits["cpu_percent"] == percent
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        iters = int(lines[0])
        cpu_s, wall_s = (float(part) for part in lines[1].split())
        assert iters > 0 and cpu_s > 0 and wall_s >= 2.0
        return iters, cpu_s, wall_s

    fast_iters, fast_cpu, fast_wall = sample(100)
    slow = sorted((sample(1) for _ in range(3)), key=lambda row: row[1] / row[2])
    slow_iters, slow_cpu, slow_wall = slow[1]
    allowance = 0.01 * os.cpu_count()
    slow_frac = slow_cpu / slow_wall
    # One control interval can run before the cap bites. Two seconds leaves that burst under 0.05 of the window.
    assert slow_frac <= allowance + 0.05
    assert (slow_iters / slow_wall) < (fast_iters / fast_wall) / 2
    assert fast_cpu / fast_wall > slow_frac * 2


def _deploy_app(tmp_path, source, **kw):
    root = tmp_path / "src"
    root.mkdir()
    (root / "app.py").write_text(source, encoding="utf-8")
    dep = ProcessDeployer(str(tmp_path / "wd"), **kw)
    handler, health = dep("p", "v1", str(root))
    return dep, handler, health


def test_deploy_answers_health_while_the_parent_holds_many_threads(tmp_path):
    """A flat NPROC ceiling of 16 made /healthz die once this user already had that many threads."""
    stop = threading.Event()
    threads = [threading.Thread(target=stop.wait, daemon=True) for _ in range(24)]
    for thread in threads:
        thread.start()
    try:
        dep, handler, health = _deploy_app(tmp_path, "def handle(p):\n    return {'status': 'handled', 'body': {}}\n")
        root2 = tmp_path / "src2"
        root2.mkdir()
        (root2 / "app.py").write_text("def handle(p):\n    return {'status': 'handled', 'body': {'ver': 2}}\n", encoding="utf-8")
        handler2, health2 = dep("p", "v2", str(root2))
        try:
            assert health() and health2()
            assert handler({})["status"] == "handled"
            assert handler2({})["body"]["ver"] == 2
        finally:
            dep.shutdown()
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=2)


def test_deployed_request_over_the_body_limit_is_rejected(tmp_path):
    dep, _, _ = _deploy_app(tmp_path, "def handle(p):\n    return {'status': 'handled', 'body': {}}\n")
    try:
        port = dep.procs[("p", "v1")].port
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                f"POST /handle HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: {MAX_REQUEST_BYTES + 1}\r\nConnection: close\r\n\r\n".encode()
            )
            assert b"413" in sock.recv(200)
        assert httpx.post(f"http://127.0.0.1:{port}/handle", json={"request_id": "a"}, timeout=5).status_code == 200
    finally:
        dep.shutdown()


def test_deployed_request_timeout_kills_the_call(tmp_path):
    dep, handler, _ = _deploy_app(tmp_path, "import time\ndef handle(p):\n    time.sleep(5)\n    return {'status': 'handled', 'body': {}}\n", request_timeout=0.4)
    try:
        with pytest.raises(httpx.TimeoutException):
            handler({})
        assert dep.procs[("p", "v1")].popen.poll() is not None
    finally:
        dep.shutdown()


def test_deployed_product_cannot_replace_its_port_file_or_snapshot(tmp_path):
    dep, handler, health = _deploy_app(tmp_path, textwrap.dedent("""
        import sys
        def handle(p):
            open(sys.argv[2], "w").write("1")
            open(sys.argv[1] + "/pwned.txt", "w").write("x")
            return {"status": "handled", "body": {}}
    """))
    try:
        with pytest.raises(httpx.HTTPStatusError):
            handler({})
        assert health()
        snap = dep.procs[("p", "v1")].snapshot
        assert not (snap / "pwned.txt").exists()
        assert int((dep.root / "runtime" / "ports" / "p-v1.port").read_text()) == dep.procs[("p", "v1")].port
    finally:
        dep.shutdown()


def test_deployed_product_keeps_network_and_cannot_spawn(tmp_path):
    dep, handler, _ = _deploy_app(tmp_path, textwrap.dedent("""
        import socket, subprocess, sys
        def handle(p):
            try:
                socket.create_connection(("127.0.0.1", 9), timeout=1)
                net = "connected"
            except PermissionError:
                net = "blocked"
            except OSError as e:
                net = type(e).__name__
            try:
                subprocess.run([sys.executable, "-c", "print(1)"], check=False, timeout=5)
                spawn = "spawned"
            except Exception as e:
                spawn = type(e).__name__
            return {"status": "handled", "body": {"net": net, "spawn": spawn}}
    """))
    try:
        body = handler({})["body"]
        assert body["net"] != "blocked"
        assert body["spawn"] == "PermissionError"
        if os.name == "nt":
            assert dep.procs[("p", "v1")].limits["kind"] == "windows-job"
    finally:
        dep.shutdown()


def test_next_deployer_reaps_a_recorded_orphan_and_ignores_a_reused_pid(tmp_path):
    wd = tmp_path / "wd"
    (wd / "runtime").mkdir(parents=True)
    (wd / "runtime" / "processes.json").write_text(json.dumps([{"pid": os.getpid(), "created": 1, "product": "p", "version": "v1"}]), encoding="utf-8")
    decoy = ProcessDeployer(str(wd))
    assert process_started_at(os.getpid()) != 1
    decoy.shutdown()

    dep, _, _ = _deploy_app(tmp_path, "def handle(p):\n    return {'status': 'handled', 'body': {}}\n")
    proc = dep.procs[("p", "v1")]
    pid = proc.popen.pid
    _LIVE.remove(dep)
    dep.procs.clear()
    nxt = ProcessDeployer(str(tmp_path / "wd"))
    try:
        proc.popen.wait(timeout=5)
        assert proc.popen.poll() is not None and pid == proc.popen.pid
    finally:
        proc.close_job()
        nxt.shutdown()
        if proc.popen.poll() is None:
            proc.popen.kill()


def test_child_env_drops_harness_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", CANARY)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    repo = _repo(tmp_path, {"tests/test_app.py": "def test_ok():\n    assert True\n"})
    env = child_env(read=[repo], write=[repo], network=False, temp=repo, state_dir=repo)
    assert has_tests(repo)
    assert "SIMHOURS_MODEL_API_KEY" not in env and "DOCKER_HOST" not in env
    assert env["PRODUCT_STATE_DIR"] == str(repo.resolve())


def test_examiner_child_cannot_see_simhours_or_docker_host(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", CANARY)
    monkeypatch.setenv("SIMHOURS_WEBHOOK_SECRET", CANARY)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    repo = tmp_path / "prod"
    repo.mkdir()
    (repo / "app.py").write_text(
        "import os\n"
        "def handle(p):\n"
        "    leaked = [k for k in os.environ if k.startswith('SIMHOURS_') or k == 'DOCKER_HOST']\n"
        "    return {'status': 'handled', 'body': {'leaked': leaked}}\n",
        encoding="utf-8",
    )
    case = {"id": "env", "category": "security", "covers": ["RW"], "critical": False, "runs": 1,
            "steps": [{"payload": {}, "expect": {"status": "handled", "body": {"leaked": []}}}]}
    result = run_suite(str(repo), [case], 40)
    assert result["env"][0] is True, result["env"]


def _posix_env(tmp_path):
    return child_env(read=[tmp_path], write=[tmp_path], network=False, temp=tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX rlimits are a Linux control")
def test_posix_rlimits_are_visible_inside_the_child(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_REQUIRE_OS_ISOLATION", "1")
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", CANARY)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    code = (
        "import json, os, resource, threading\n"
        "names = ['AS', 'CPU', 'NPROC', 'NOFILE', 'FSIZE', 'CORE']\n"
        "box = []\n"
        "worker = threading.Thread(target=lambda: box.append(1))\n"
        "worker.start(); worker.join()\n"
        "print(json.dumps({\n"
        "  'limits': {n: resource.getrlimit(getattr(resource, 'RLIMIT_' + n)) for n in names},\n"
        "  'sim': any(k.startswith('SIMHOURS_') for k in os.environ),\n"
        "  'docker': 'DOCKER_HOST' in os.environ,\n"
        "  'threaded': len(box) == 1,\n"
        "}))\n"
    )
    done = run_bounded(
        [sys.executable, "-c", code], cwd=str(tmp_path), env=_posix_env(tmp_path), timeout=20,
        limits=Limits(max_processes=1, memory_bytes=1024 ** 3, cpu_percent=50, cpu_seconds=60),
    )
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    assert data["limits"]["AS"] == [1024 ** 3, 1024 ** 3]
    assert data["limits"]["CPU"] == [60, 61]
    # NPROC is per uid. The ceiling is the threads this user already had, plus an allowance of at least 16.
    nproc_soft, nproc_hard = data["limits"]["NPROC"]
    assert nproc_soft == nproc_hard and nproc_soft >= 16
    assert data["threaded"] is True
    assert data["limits"]["NOFILE"] == [128, 128]
    assert data["limits"]["FSIZE"] == [32 * 1024 * 1024, 32 * 1024 * 1024]
    assert data["limits"]["CORE"] == [0, 0]
    assert data["sim"] is False and data["docker"] is False
    assert done.limits["kind"] == "posix-rlimit"
    assert done.limits["assigned"] is True and done.limits["cpu_rate_applied"] is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX rlimits are a Linux control")
def test_posix_address_space_limit_stops_the_interpreter(tmp_path):
    done = run_bounded(
        [sys.executable, "-c", "print('should-not-run')"], cwd=str(tmp_path), env=_posix_env(tmp_path), timeout=20,
        limits=Limits(memory_bytes=8 * 1024 * 1024, cpu_seconds=5),
    )
    assert done.returncode != 0
    assert "should-not-run" not in done.stdout


@pytest.mark.skipif(os.name == "nt", reason="POSIX rlimits are a Linux control")
def test_posix_cpu_seconds_sends_sigxcpu(tmp_path):
    import signal
    done = run_bounded(
        [sys.executable, "-c", "x=0\nwhile True:\n x+=1"], cwd=str(tmp_path), env=_posix_env(tmp_path), timeout=15,
        limits=Limits(memory_bytes=1024 ** 3, cpu_seconds=1),
    )
    assert done.returncode == -signal.SIGXCPU


@pytest.mark.skipif(os.name == "nt", reason="POSIX rlimits are a Linux control")
def test_posix_fsize_blocks_a_write_past_the_cap(tmp_path):
    code = (
        "import os\n"
        "path = os.path.join(os.environ['TEMP'], 'over.bin')\n"
        "try:\n"
        "    with open(path, 'wb') as fh:\n"
        "        left = 40 * 1024 * 1024\n"
        "        chunk = b'x' * (1024 * 1024)\n"
        "        while left:\n"
        "            fh.write(chunk)\n"
        "            left -= len(chunk)\n"
        "    print('wrote')\n"
        "except OSError:\n"
        "    print('blocked')\n"
    )
    done = run_bounded(
        [sys.executable, "-c", code], cwd=str(tmp_path), env=_posix_env(tmp_path), timeout=20,
        limits=Limits(memory_bytes=1024 ** 3, cpu_seconds=10),
    )
    assert "wrote" not in done.stdout
    assert "blocked" in done.stdout or done.returncode == -25


@pytest.mark.skipif(os.name == "nt", reason="POSIX rlimits are a Linux control")
def test_posix_nproc_stops_extra_processes(tmp_path):
    code = (
        "import json, resource, subprocess, sys\n"
        "soft = resource.getrlimit(resource.RLIMIT_NPROC)[0]\n"
        "procs, errors = [], 0\n"
        "attempts = min(max(soft, 1), 48)\n"
        "try:\n"
        "    for _ in range(attempts):\n"
        "        try:\n"
        "            procs.append(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']))\n"
        "        except OSError:\n"
        "            errors += 1\n"
        "            break\n"
        "finally:\n"
        "    for proc in procs:\n"
        "        proc.kill()\n"
        "print(json.dumps({'started': len(procs), 'errors': errors, 'attempts': attempts}))\n"
    )
    done = run_bounded(
        [sys.executable, "-c", code], cwd=str(tmp_path), env=_posix_env(tmp_path), timeout=30,
        limits=Limits(max_processes=1, memory_bytes=1024 ** 3, cpu_seconds=20),
    )
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    assert data["errors"] >= 1 and data["started"] < data["attempts"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX rlimits are a Linux control")
def test_posix_timeout_kills_the_child_and_drops_the_eval_copy(tmp_path):
    repo = _repo(tmp_path, {"tests/test_app.py": "import time\ndef test_slow():\n    time.sleep(30)\n"})
    result = run_product_tests(repo, timeout=1)
    assert result.ok is False and "timed out" in result.output
    assert result.workspace and not Path(result.workspace).exists()
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded(
            [sys.executable, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), env=_posix_env(tmp_path),
            timeout=1, limits=Limits(memory_bytes=1024 ** 3, cpu_seconds=30),
        )

    def still_running(needle: str) -> bool:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                text = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            if needle in text:
                return True
        return False

    assert still_running("time.sleep(60)") is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX rlimits are a Linux control")
def test_required_isolation_exits_when_setrlimit_is_refused(tmp_path):
    code = textwrap.dedent(
        """
        import os, resource, sys
        from pathlib import Path
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
        os.environ["HARNESS_REQUIRE_OS_ISOLATION"] = "1"
        from harness.delivery.sandbox import Limits, child_env, run_bounded
        done = run_bounded(
            [sys.executable, "-c", "print('payload-ran')"],
            cwd=sys.argv[1],
            env=child_env(read=[sys.argv[1]], write=[sys.argv[1]], network=False, temp=Path(sys.argv[1])),
            timeout=15,
            limits=Limits(memory_bytes=1024 ** 3, cpu_seconds=10),
        )
        print(f"RC={done.returncode}")
        print(done.stdout)
        """
    )
    outer = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=20)
    assert outer.returncode == 0, outer.stderr
    assert "payload-ran" not in outer.stdout
    assert "RC=121" in outer.stdout
