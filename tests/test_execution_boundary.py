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


def test_failing_product_pytest_prevents_release(tmp_path):
    pipe, db, reg = _pipe(tmp_path, Files("def test_bad():\n    assert False\n"), attempts=1)
    mkorder(db, "o1")
    pipe.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None
    err = db.conn.execute("SELECT error FROM stage_ledger WHERE stage='EVALUATE'").fetchone()[0]
    assert "assert False" in err or "failed" in err


def test_malformed_product_test_prevents_release(tmp_path):
    pipe, db, reg = _pipe(tmp_path, Files("def test_bad(\n"), attempts=1)
    mkorder(db, "o1")
    pipe.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None
    err = db.conn.execute("SELECT error FROM stage_ledger WHERE stage='EVALUATE'").fetchone()[0]
    assert "SyntaxError" in err or "ERROR" in err


def test_product_test_timeout_prevents_release(tmp_path):
    pipe, db, reg = _pipe(tmp_path, Files("import time\ndef test_slow():\n    time.sleep(30)\n"), timeout=2, attempts=1)
    mkorder(db, "o1")
    started = time.monotonic()
    pipe.run_order("o1")
    assert time.monotonic() - started < 20
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None
    err = db.conn.execute("SELECT error FROM stage_ledger WHERE stage='EVALUATE'").fetchone()[0]
    assert "timed out" in err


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


@pytest.mark.skipif(os.name != "nt", reason="job objects are the Windows control; POSIX rlimits are not executed on this host")
def test_windows_job_rejects_a_second_process():
    code = "import subprocess,sys\ntry:\n subprocess.run([sys.executable,'-c','print(1)'],check=True,timeout=10)\n print('SPAWNED')\nexcept Exception as e:\n print(type(e).__name__)\n"
    done = run_bounded([sys.executable, "-I", "-c", code], cwd=os.getcwd(), env=scrubbed_env(), timeout=20,
                       limits=Limits(max_processes=1, memory_bytes=512 * 1024 * 1024, cpu_percent=50))
    assert done.limits["kind"] == "windows-job" and done.limits["assigned"] is True
    assert "SPAWNED" not in done.stdout and "OSError" in done.stdout


@pytest.mark.skipif(os.name != "nt", reason="job objects are the Windows control")
def test_windows_job_memory_cap_stops_a_large_allocation():
    code = "b=bytearray(200*1024*1024); print(len(b))"
    done = run_bounded([sys.executable, "-I", "-c", code], cwd=os.getcwd(), env=scrubbed_env(), timeout=20,
                       limits=Limits(max_processes=2, memory_bytes=80 * 1024 * 1024, cpu_percent=50))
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
    code = "import time\nn=0\nend=time.perf_counter()+0.4\nwhile time.perf_counter()<end:\n n+=1\nprint(n)\n"
    fast = run_bounded([sys.executable, "-I", "-c", code], cwd=os.getcwd(), env=scrubbed_env(), timeout=15,
                       limits=Limits(max_processes=1, memory_bytes=512 * 1024 * 1024, cpu_percent=100))
    slow = run_bounded([sys.executable, "-I", "-c", code], cwd=os.getcwd(), env=scrubbed_env(), timeout=15,
                       limits=Limits(max_processes=1, memory_bytes=512 * 1024 * 1024, cpu_percent=1))
    assert fast.limits["cpu_rate_applied"] and slow.limits["cpu_rate_applied"]
    assert int(slow.stdout.strip()) < int(fast.stdout.strip()) / 3


def _deploy_app(tmp_path, source, **kw):
    root = tmp_path / "src"
    root.mkdir()
    (root / "app.py").write_text(source, encoding="utf-8")
    dep = ProcessDeployer(str(tmp_path / "wd"), **kw)
    handler, health = dep("p", "v1", str(root))
    return dep, handler, health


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
