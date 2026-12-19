import hashlib, hmac, json, os, subprocess, sys, threading, time, httpx, pytest
from fastapi.testclient import TestClient
from harness.core.config import Config
from harness.core.db import Db
from harness.api.main import create_app
from harness.delivery.process_deployer import ProcessDeployer, DeployError
from harness.core.registry import Registry
from harness.delivery.pipeline import Pipeline
from test_examiner import ImplAgent, AllCovering, GOOD_CASES, APP
from test_pipeline import FakeWorld, mkorder, state
from harness.verification.independent_examiner import IndependentExaminer

def code(ver, extra=""):
    return (f'import os, time, json\nVER = "{ver}"\n'
            'def handle(p):\n    d = os.environ["PRODUCT_STATE_DIR"]\n' + extra +
            '    return {"status": "handled", "body": {"ver": VER, "pid": os.getpid(), "key": bool(os.environ.get("SIMHOURS_MODEL_API_KEY"))}}\n')

def repo(tmp_path, name, src):
    d = tmp_path / name; d.mkdir(); (d / "app.py").write_text(src); return str(d)

@pytest.fixture
def dep(tmp_path):
    d = ProcessDeployer(str(tmp_path / "wd"), drain_seconds=3); yield d; d.shutdown()

S = "sekret"; CFG = Config("", "", "", 0.0, "", "./workdir", 8080, S)
def post(c, path, body):
    raw = json.dumps(body).encode(); ts = int(time.time())
    return c.post(path, content=raw, headers=__import__("sw").headers(S, raw, ts))


def test_runs_as_separate_process_and_is_healthy(tmp_path, dep):
    h, health = dep("p", "v1", repo(tmp_path, "r1", code("v1")))
    r = h({"request_id": "a"})
    assert r["status"] == "handled" and r["body"]["pid"] != os.getpid() and health()

def test_secrets_not_visible_to_product(tmp_path, dep, monkeypatch):
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", "TOPSECRET")
    h, _ = dep("p", "v1", repo(tmp_path, "r1", code("v1")))
    assert h({})["body"]["key"] is False

def test_live_product_gets_app_token_only(tmp_path, dep, monkeypatch):
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", "TOPSECRET")
    src = ('import os\n'
           'def handle(p):\n'
           '    return {"status": "handled", "body": {'
           '"app": os.environ.get("WORLD_APP_TOKEN") == "app-secret",'
           '"url": os.environ.get("WORLD_MCP_URL") == "https://world.example/mcp",'
           '"factory": bool(os.environ.get("WORLD_FACTORY_TOKEN") or os.environ.get("FACTORY_TOKEN")),'
           '"model": bool(os.environ.get("SIMHOURS_MODEL_API_KEY"))}}\n')
    dep.bind_world("p", {"mcp_url": "https://world.example/mcp", "app_token": "app-secret", "factory_token": "factory-secret"})
    h, _ = dep("p", "v1", repo(tmp_path, "r1", src))
    body = h({})["body"]
    assert body == {"app": True, "url": True, "factory": False, "model": False}

def test_snapshot_is_immutable(tmp_path, dep):
    r1 = repo(tmp_path, "r1", code("v1")); h, _ = dep("p", "v1", r1)
    open(os.path.join(r1, "app.py"), "w").write(code("CHANGED"))
    assert h({})["body"]["ver"] == "v1"

def test_broken_version_fails_deploy_with_log_and_leaves_nothing(tmp_path, dep):
    with pytest.raises(DeployError, match="exited during startup"):
        dep("p", "v2", repo(tmp_path, "bad", "raise RuntimeError('boom at import')\n"))
    assert ("p", "v2") not in dep.procs

def test_blue_green_side_by_side_then_retire(tmp_path, dep):
    reg = Registry(Db())
    for v in ("v1", "v2"):
        h, hl = dep("p", v, repo(tmp_path, v, code(v))); reg.register("p", v, h, hl)
    assert reg.activate("p", "v1")
    assert reg.resolve("p")[1]({})["body"]["ver"] == "v1"
    assert dep.procs[("p", "v1")].popen.poll() is None and dep.procs[("p", "v2")].popen.poll() is None  # both alive
    assert reg.activate("p", "v2") and reg.resolve("p")[1]({})["body"]["ver"] == "v2"
    old = dep.procs[("p", "v1")].popen
    dep.retire("p", {"v2"}); assert old.poll() is not None and ("p", "v1") not in dep.procs

def test_no_dropped_requests_during_switch(tmp_path, dep):
    db = Db(); app = create_app(CFG, db, deployer=None); c = TestClient(app); reg = app.state.registry
    for v in ("v1", "v2"):
        h, hl = dep("p", v, repo(tmp_path, v, code(v))); reg.register("p", v, h, hl)
    reg.activate("p", "v1")
    results, stop = [], threading.Event()
    def traffic(k):
        i = 0
        while not stop.is_set():
            i += 1; r = post(c, "/deliver", {"product_id": "p", "request_id": f"t{k}-{i}", "payload": {}}).json()
            results.append((r["status"], r["version"]))
    ts = [threading.Thread(target=traffic, args=(k,)) for k in range(4)]; [t.start() for t in ts]
    time.sleep(0.8); assert reg.activate("p", "v2"); time.sleep(0.8)
    dep.retire("p", {"v2"}); time.sleep(0.4); stop.set(); [t.join() for t in ts]
    assert len(results) > 20
    assert all(s == "handled" for s, _ in results), [x for x in results if x[0] != "handled"][:5]
    seen = {v for _, v in results}; assert seen == {"v1", "v2"}
    first_v2 = results.index(next(r for r in results if r[1] == "v2")); assert all(v == "v2" for _, v in results[first_v2 + 20:])

def test_crashed_process_restarts_transparently(tmp_path, dep):
    h, hl = dep("p", "v1", repo(tmp_path, "r1", code("v1")))
    pid1 = h({})["body"]["pid"]; dep.procs[("p", "v1")].popen.kill(); dep.procs[("p", "v1")].popen.wait()
    assert hl() is False
    assert h({})["body"]["pid"] != pid1 and hl() is True

def test_retire_drains_inflight_request(tmp_path, dep):
    slow = code("v1", "    time.sleep(1.0)\n")
    h, _ = dep("p", "v1", repo(tmp_path, "s", slow)); dep("p", "v2", repo(tmp_path, "f", code("v2")))
    out = []; t = threading.Thread(target=lambda: out.append(h({"request_id": "x"}))); t.start(); time.sleep(0.3)
    dep.retire("p", {"v2"}); t.join()
    assert out and out[0]["status"] == "handled"          # not cut off by the switch

def test_state_dir_shared_across_versions(tmp_path, dep):
    w = code("v1", '    open(os.path.join(d, "n.txt"), "w").write("from v1")\n')
    r = code("v2", '    pass\n').replace('"ver": VER', '"ver": VER, "seen": open(os.path.join(d, "n.txt")).read()')
    h1, _ = dep("p", "v1", repo(tmp_path, "a", w)); h2, _ = dep("p", "v2", repo(tmp_path, "b", r))
    h1({}); assert h2({})["body"]["seen"] == "from v1"

def test_recover_restores_app_token_from_order_payload(tmp_path):
    wd = str(tmp_path / "wd"); db = Db(str(tmp_path / "h.sqlite3"))
    src = ('import os\n'
           'def handle(p):\n'
           '    return {"status": "handled", "body": {"app": os.environ.get("WORLD_APP_TOKEN") == "app-secret",'
           '"factory": bool(os.environ.get("FACTORY_TOKEN"))}}\n')
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)",
                        ("o1", "new", "live", '{"order_id":"o1","world":{"mcp_url":"https://world.example/mcp","app_token":"app-secret","factory_token":"factory-secret"}}', "t", "t"))
    d1 = ProcessDeployer(wd); d1.bind_world("prod-o1", {"mcp_url": "https://world.example/mcp", "app_token": "app-secret"})
    reg1 = Registry(db)
    h, hl = d1("prod-o1", "v1", repo(tmp_path, "a", src)); reg1.register("prod-o1", "v1", h, hl); reg1.activate("prod-o1", "v1"); d1.shutdown()
    d2 = ProcessDeployer(wd); reg2 = Registry(Db(str(tmp_path / "h.sqlite3")))
    d2.recover(reg2, Db(str(tmp_path / "h.sqlite3")))
    try:
        body = reg2.resolve("prod-o1")[1]({})["body"]
        assert body == {"app": True, "factory": False}
    finally:
        d2.shutdown()


def test_recover_after_harness_restart(tmp_path):
    wd = str(tmp_path / "wd"); db = Db(str(tmp_path / "h.sqlite3"))
    d1 = ProcessDeployer(wd); reg1 = Registry(db)
    h, hl = d1("p", "v1", repo(tmp_path, "a", code("v1"))); reg1.register("p", "v1", h, hl); reg1.activate("p", "v1"); d1.shutdown()
    d2 = ProcessDeployer(wd); reg2 = Registry(Db(str(tmp_path / "h.sqlite3")))
    assert reg2.resolve("p") is None
    d2.recover(reg2, Db(str(tmp_path / "h.sqlite3")))
    try: assert reg2.resolve("p")[1]({})["body"]["ver"] == "v1"
    finally: d2.shutdown()

def test_shutdown_stops_processes(tmp_path):
    d = ProcessDeployer(str(tmp_path / "wd")); d("p", "v1", repo(tmp_path, "a", code("v1")))
    p = d.procs[("p", "v1")].popen; d.shutdown(); assert p.poll() is not None


# ---- full pipeline with real processes ----
def test_pipeline_deploys_real_processes_and_change_order_switches(tmp_path):
    # NB: a change that breaks a carried-over regression check is blocked by the gate (see test_change_violating_regression_is_blocked)
    rem = str(tmp_path / "remote.git"); subprocess.run(["git", "init", "-q", "--bare", rem], check=True)
    db = Db(); reg = Registry(db); dep = ProcessDeployer(str(tmp_path / "wd"), drain_seconds=2)
    ag = ImplAgent(APP)
    e = IndependentExaminer(str(tmp_path / "checks"), AllCovering(GOOD_CASES), max_mutants=6)
    p = Pipeline(db, str(tmp_path / "wd"), FakeWorld(), ag, e, reg, dep, git_remote=rem, sleep=lambda s: None, test_command=(sys.executable, "-c", "raise SystemExit(0)"))
    try:
        mkorder(db, "o1"); p.run_order("o1")
        assert state(db, "o1") == "live"
        pay = {"request_id": "r1", "amount_cents": 1000, "days": 3}
        assert reg.resolve("prod-o1")[1](pay)["body"] == {"refund_cents": 1000}
        ag.code = APP.replace('{"refund_cents": amt}', '{"refund_cents": amt, "policy": "v2"}')  # v2: compatible with carried-over checks
        mkorder(db, "o2", "change", product_id="prod-o1", brief="longer window"); p.run_order("o2")
        assert state(db, "o2") == "live" and reg.active("prod-o1") == "v2"
        late = {"request_id": "r2", "amount_cents": 1000, "days": 3}
        assert reg.resolve("prod-o1")[1](late)["body"]["policy"] == "v2"      # new version live
        assert dep.procs[("prod-o1", "v1")].popen.poll() is None              # v1 kept for rollback
        assert reg.rollback("prod-o1") and "policy" not in reg.resolve("prod-o1")[1]({**late, "request_id": "r3"})["body"]
    finally:
        dep.shutdown()


def test_change_violating_regression_is_blocked_and_old_keeps_serving(tmp_path):
    rem = str(tmp_path / "remote.git"); subprocess.run(["git", "init", "-q", "--bare", rem], check=True)
    db = Db(); reg = Registry(db); dep = ProcessDeployer(str(tmp_path / "wd"))
    ag = ImplAgent(APP); e = IndependentExaminer(str(tmp_path / "checks"), AllCovering(GOOD_CASES), mutation=False)
    p = Pipeline(db, str(tmp_path / "wd"), FakeWorld(), ag, e, reg, dep, git_remote=rem, sleep=lambda s: None, test_command=(sys.executable, "-c", "raise SystemExit(0)"))
    try:
        mkorder(db, "o1"); p.run_order("o1")
        ag.code = APP.replace("days > 30", "days > 45")
        mkorder(db, "o2", "change", product_id="prod-o1", brief="x"); p.run_order("o2")
        assert state(db, "o2") == "failed" and reg.active("prod-o1") == "v1"
        assert reg.resolve("prod-o1")[1]({"request_id": "z", "amount_cents": 5, "days": 3})["status"] == "handled"  # v1 still serving
    finally:
        dep.shutdown()

def test_failed_deploy_keeps_old_version_serving(tmp_path):
    rem = str(tmp_path / "remote.git"); subprocess.run(["git", "init", "-q", "--bare", rem], check=True)
    db = Db(); reg = Registry(db); dep = ProcessDeployer(str(tmp_path / "wd"))
    ag = ImplAgent(APP); e = IndependentExaminer(str(tmp_path / "checks"), AllCovering(GOOD_CASES), mutation=False)
    p = Pipeline(db, str(tmp_path / "wd"), FakeWorld(), ag, e, reg, dep, git_remote=rem, sleep=lambda s: None, test_command=(sys.executable, "-c", "raise SystemExit(0)"))
    try:
        mkorder(db, "o1"); p.run_order("o1")
        p.deployer = lambda *a: (_ for _ in ()).throw(DeployError("cannot start"))
        mkorder(db, "o2", "change", product_id="prod-o1", brief="x"); p.run_order("o2")
        assert state(db, "o2") == "failed" and reg.active("prod-o1") == "v1"
        assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='RELEASE' ORDER BY id DESC LIMIT 1").fetchone()[0] == "deploy_failed"
    finally:
        dep.shutdown()
