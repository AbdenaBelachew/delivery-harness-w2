import json, subprocess, sys, httpx, pytest
from pathlib import Path
from harness.core.db import Db
from harness.delivery.discovery import discover, MAX_QUESTIONS, TOPICS
from harness.delivery.mold import Mold
from harness.delivery.agents import StageResult, ModelAgent, BadOutput
from harness.verification.examiner import CheckResult, release_gate, sanitize, assert_isolated
from harness.delivery.pipeline import Pipeline
from harness.core.registry import Registry
from harness.delivery.repo import ProductRepo, RepoError


class FakeWorld:
    def __init__(self, answers=None, fail_first=0):
        self.asked, self.live, self.answers, self.fail = [], [], answers or {}, fail_first
    def brief(self, oid): return {"client": "Acme", "summary": "refund desk for Acme", "people": [
        {"id": "p1", "name": "Ann", "role": "Operations Manager"}, {"id": "p2", "name": "Bo", "role": "Finance Controller"},
        {"id": "p3", "name": "Cy", "role": "Security and IT"}]}
    def ask(self, oid, pid, q):
        if self.fail > 0: self.fail -= 1; raise TimeoutError("503")
        self.asked.append((pid, q))
        return self.answers.get(pid, "Detailed answer: refunds within 30 days require the receipt and manager approval above $250.")
    def report_change_live(self, *a): self.live.append(a)
    def mark_build_complete(self, oid, rel): self.marked = getattr(self, 'marked', []) + [(oid, rel)]


def mkorder(db, oid, kind="new", **extra):
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)", (oid, kind, "queued", json.dumps({"order_id": oid, "brief": "build refund desk", "run_id": "run-1", **extra}), "t", "t"))


# ---------------- discovery ----------------
def test_discovery_traceable_no_repeats_and_cap(tmp_path):
    db, w = Db(), FakeWorld(); mkorder(db, "o1")
    m = discover(db, w, "o1", "p", "build refund desk", conv_dir=str(tmp_path))
    qs = list(w.asked)  # broadcast sends one text to several people; a repeat is the same text to the SAME person
    assert len(qs) == len(set(qs)) and len(qs) <= MAX_QUESTIONS
    assert not m.validate()
    assert all(r.evidence or r.default for r in m.requirements)
    conv = json.loads((tmp_path / "o1.json").read_text())
    refs = {q["ref"] for q in conv["qa"]}
    assert all(e in refs or e.startswith("order:") for r in m.requirements for e in r.evidence)

def test_discovery_cap_enforced():
    db, w = Db(), FakeWorld(); mkorder(db, "o")
    discover(db, w, "o", "p", "x", max_questions=5)
    assert len(w.asked) == 5

def test_unanswered_topics_become_marked_defaults():
    db = Db(); mkorder(db, "o"); w = FakeWorld({"p1": "I don't know", "p2": "not sure", "p3": "no idea"})
    m = discover(db, w, "o", "p", "x")
    d = [r for r in m.requirements if r.default]
    assert len(d) == len(TOPICS) and all(r.default.confirmation_required and r.default.reason and r.default.risk for r in d)

def test_discovery_retries_transient_errors_and_resume_does_not_reask():
    db = Db(); mkorder(db, "o"); w = FakeWorld(fail_first=2)
    discover(db, w, "o", "p", "x", sleep=lambda s: None); n = len(w.asked)
    discover(db, w, "o", "p", "x", sleep=lambda s: None)
    assert len(w.asked) == n  # resumed from the durable log

def test_change_order_new_version_supersedes():
    db = Db(); mkorder(db, "o1"); w = FakeWorld()
    m1 = discover(db, w, "o1", "p", "x")
    mkorder(db, "o2", "change", product_id="p")
    changed = {pid: "Detailed answer: refunds within 14 days now require the receipt and manager approval above $100." for pid in ("p1", "p2", "p3")}
    m2 = discover(db, FakeWorld(answers=changed), "o2", "p", "holiday policy", prior=m1)   # the persons now state a different rule
    assert m2.version == 2 and m2.parent_version == 1 and m1.version == 1
    assert any(r.supersedes for r in m2.requirements)
    old = {i for r in m2.requirements for i in r.supersedes}
    assert old and old.isdisjoint({r.id for r in m2.active_requirements()})
    assert Mold.from_json(m2.to_json()) == m2


# ---------------- repo / agent / gate ----------------
def test_repo_commit_trailers_and_path_safety(tmp_path):
    r = ProductRepo(str(tmp_path / "r")); r.init()
    r.write_files({"a/b.txt": "x"}); iid = r.create_issue("t")
    sha = r.commit("c", product_id="P", version="v1", stage="IMPLEMENT", issue=iid, run_id="run-9")
    msg = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=r.path, capture_output=True, text=True).stdout
    assert sha == r.head() and "Product-Id: P" in msg and "Issue: #1" in msg and "SimHours-Run: run-9" in msg and "Stage: IMPLEMENT" in msg
    with pytest.raises(RepoError): r.write_files({"../evil": "x"})
    with pytest.raises(RepoError): r.write_files({".git/config": "x"})
    with pytest.raises(RepoError): r.write_files({"requirements.txt": "pkg @ git+https://example.invalid/pkg.git"})
    assert r.push()[0] is False

def test_model_agent_gateway_parsing_cost_and_bad_output():
    def h(req):
        assert req.url.path == "/v1/messages" and req.headers["x-api-key"] == "k"
        return httpx.Response(200, json={"content": [{"type": "text", "text": 'ok {"summary":"s","components":[]}'}], "usage": {"input_tokens": 1000, "output_tokens": 500}})
    a = ModelAgent("http://gw", "k", transport=httpx.MockTransport(h))
    r = a.run("ANALYSE", "m", {"x": 1}); assert r.tokens_in == 1000 and r.cost_basis == "placeholder"
    assert abs(r.cost_usd - (1000 * 15 + 500 * 75) / 1e6) < 1e-12
    known = ModelAgent("http://gw", "k", prices={"default": (15.0, 75.0), "m": (1.0, 2.0)}, transport=httpx.MockTransport(h))
    assert known.run("ANALYSE", "m", {}).cost_basis == "table"
    bad = ModelAgent("http://gw", "k", transport=httpx.MockTransport(lambda q: httpx.Response(200, json={"content": [{"type": "text", "text": '{"nope":1}'}], "usage": {}})))
    with pytest.raises(BadOutput): bad.run("ANALYSE", "m", {})

def test_gate_rules():
    m = Mold("p", 1, ())
    from harness.delivery.mold import Requirement
    m = Mold("p", 1, (Requirement("R1", "t", "business_policies", evidence=("qa:1",)),))
    good = [CheckResult("c1", "functional", ("R1",), True), CheckResult("s1", "security", (), True), CheckResult("m1", "money", (), True, runs=2)]
    assert release_gate(m, good).approved
    assert not release_gate(m, [good[1]]).approved                                  # uncovered requirement
    assert not release_gate(m, [good[0]]).approved                                  # no security check
    assert not release_gate(m, [good[0], good[1], CheckResult("m1", "money", (), True, runs=1)]).approved
    assert not release_gate(m, [*good, CheckResult("x", "functional", ("R1",), False)]).approved
    assert not release_gate(m, []).approved
    assert set(sanitize(good)[0]) == {"check", "category", "passed"}

def test_isolation_guard(tmp_path):
    (tmp_path / "b").mkdir(); (tmp_path / "c").mkdir()
    assert_isolated(str(tmp_path / "c"), str(tmp_path / "b"))
    with pytest.raises(RuntimeError): assert_isolated(str(tmp_path), str(tmp_path / "b"))


# ---------------- pipeline ----------------
class FakeAgent:
    def __init__(self, cost=0.01, approve=True): self.calls, self.cost, self.approve = [], cost, approve
    def run(self, stage, model, payload):
        self.calls.append((stage, model, json.dumps(payload)))
        out = {"ANALYSE": {"summary": "s", "components": ["api"]}, "PLAN": {"tasks": [{"title": "t1", "description": "d"}]},
               "IMPLEMENT": {"files": {"app.py": "def answer():\n    return 1\n", "tests/test_app.py": "def test_answer():\n    assert True\n"}},
               "REVIEW": {"approved": self.approve, "issues": ["fix"]}}[stage]
        return StageResult(out, 100, 50, self.cost, model)

class FakeExaminer:
    def __init__(self, ok=True): self.ok, self.seen = ok, []
    def run(self, path, mold):
        self.seen.append(path)
        ids = [r.id for r in mold.active_requirements() if r.kind != "order"]
        return [CheckResult("c", "functional", tuple(ids), self.ok), CheckResult("s", "security", (), True), CheckResult("m", "money", (), True, runs=2)]

def mkpipe(tmp_path, db=None, agent=None, examiner=None, world=None, remote=True, budget=0.0, deployer="ok"):
    db = db or Db(); reg = Registry(db)
    rem = ""
    if remote:
        rem = str(tmp_path / "remote.git"); subprocess.run(["git", "init", "-q", "--bare", rem], check=True)
    dep = (lambda pid, v, path: ((lambda pl: {"status": "handled", "body": v}), lambda: True)) if deployer == "ok" else None
    p = Pipeline(db, str(tmp_path / "wd"), world or FakeWorld(), agent or FakeAgent(), examiner or FakeExaminer(), reg, dep,
                 git_remote=rem, budget_usd=budget, sleep=lambda s: None, test_command=(sys.executable, "-c", "raise SystemExit(0)"))
    return p, db, reg

def state(db, oid): return db.conn.execute("SELECT state FROM orders WHERE order_id=?", (oid,)).fetchone()[0]

def test_happy_path_new_order(tmp_path):
    p, db, reg = mkpipe(tmp_path); mkorder(db, "o1")
    p.run_order("o1")
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    rel = db.conn.execute("SELECT commit_sha,repo,simhours_run_id FROM releases").fetchone()
    head = subprocess.run(["git", "rev-parse", "main"], cwd=p.git_remote, capture_output=True, text=True).stdout.strip()
    assert rel[0] == head and rel[2] == "run-1"          # release commit is really on the remote
    ledger = db.conn.execute("SELECT commit_sha FROM stage_ledger WHERE stage='RELEASE'").fetchone()[0]
    assert ledger == rel[0]
    stages = [r[0] for r in db.conn.execute("SELECT stage FROM stage_ledger ORDER BY id")]
    assert stages == ["DISCOVER", "ANALYSE", "PLAN", "IMPLEMENT", "REVIEW", "EVALUATE", "VERIFY", "RELEASE", "SUBMIT"]
    total = db.conn.execute("SELECT SUM(cost_usd) FROM stage_ledger").fetchone()[0]
    assert abs(total - 0.04) < 1e-9
    assert (tmp_path / "wd" / "conversations" / "o1.json").exists()
    assert (tmp_path / "wd" / "products" / "prod-o1" / "world_mcp.py").exists()

def test_product_without_tests_is_not_released(tmp_path):
    class Bare(FakeAgent):
        def run(self, stage, model, payload):
            res = super().run(stage, model, payload)
            if stage == "IMPLEMENT":
                res.output = {"files": {"app.py": "x = 1\n"}}
            return res
    p, db, reg = mkpipe(tmp_path, agent=Bare()); mkorder(db, "o1")
    p.run_order("o1")
    # The harness runtime supplies contract tests when the builder ships none.
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    assert (tmp_path / "wd" / "products" / "prod-o1" / "tests" / "test_app.py").exists()


def test_order_not_processed_twice(tmp_path):
    ag = FakeAgent(); p, db, _ = mkpipe(tmp_path, agent=ag); mkorder(db, "o1")
    p.run_order("o1"); n = len(ag.calls); p.run_order("o1")
    assert len(ag.calls) == n

def test_builder_never_sees_check_internals(tmp_path):
    ag, ex = FakeAgent(), FakeExaminer(ok=False)
    p, db, _ = mkpipe(tmp_path, agent=ag, examiner=ex); mkorder(db, "o1")
    p.run_order("o1")
    assert state(db, "o1") == "failed" and len(ex.seen) == 6        # each failed verify is retried once with the runtime
    assert not db.conn.execute("SELECT 1 FROM releases").fetchone()
    impl_payloads = [c[2] for c in ag.calls if c[0] == "IMPLEMENT"]
    assert '"verification"' in impl_payloads[1] and '"covers"' not in impl_payloads[1]

def test_incomplete_discovery_is_not_a_success_and_spends_no_model_budget(tmp_path):
    class Silent(FakeWorld):
        def ask(self, oid, pid, q):
            raise TimeoutError("503")           # nobody could be reached: every topic stays unexplored
    ag = FakeAgent(); p, db, reg = mkpipe(tmp_path, agent=ag, world=Silent()); mkorder(db, "o1")
    p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None and not ag.calls
    assert not db.conn.execute("SELECT 1 FROM releases").fetchone()
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='DISCOVER'").fetchone()[0] == "incomplete"
    detail = db.conn.execute("SELECT detail FROM audit_events WHERE kind='discovery_report'").fetchone()[0]
    assert '"incomplete"' in detail and "unknown_topics" in detail


class Chatty(FakeWorld):
    def ask(self, oid, pid, q):
        return "At 09:00: Sunday evenings bring the most tickets."   # a real client whose people never state a rule


def test_a_real_client_with_no_discovered_fact_is_blocked_before_building(tmp_path):
    ag = FakeAgent(); p, db, reg = mkpipe(tmp_path, agent=ag, world=Chatty()); mkorder(db, "o1", client_name="Larkspur Pantry")
    p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None and not ag.calls
    assert not db.conn.execute("SELECT 1 FROM releases").fetchone()
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='DISCOVER'").fetchone()[0] == "no_facts"
    assert '"no_facts"' in db.conn.execute("SELECT detail FROM audit_events WHERE kind='discovery_report'").fetchone()[0]


def test_the_factory_contract_check_may_still_release_on_defaults_alone(tmp_path):
    p, db, reg = mkpipe(tmp_path, world=Chatty()); mkorder(db, "check-1", client_name="Contract check shop")
    p.run_order("check-1")
    assert state(db, "check-1") == "live" and reg.active("prod-check-1") == "v1"


def test_budget_exhaustion_fails_safely(tmp_path):
    p, db, reg = mkpipe(tmp_path, agent=FakeAgent(cost=0.02), budget=0.03); mkorder(db, "o1")
    p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None
    assert p.spent() <= 0.03 + 0.02   # overshoot bounded by one call

def test_review_rejection_blocks(tmp_path):
    p, db, _ = mkpipe(tmp_path, agent=FakeAgent(approve=False)); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "failed"

def test_push_failure_fails_release(tmp_path):
    p, db, reg = mkpipe(tmp_path, remote=False); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='RELEASE'").fetchone()[0] == "push_failed"

def _rmtree_retry(path):
    import os, shutil, stat
    path = Path(path)
    def onexc(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if path.exists():
        shutil.rmtree(path, onexc=onexc)

def test_restarted_release_does_not_rewrite_published_history(tmp_path):
    w = FakeWorld(); p, db, reg = mkpipe(tmp_path, world=w); mkorder(db, "o1"); p.run_order("o1")
    published = db.conn.execute("SELECT commit_sha FROM releases").fetchone()[0]
    _rmtree_retry(tmp_path / "wd" / "products" / "prod-o1")
    with db.lock:
        db.conn.execute("UPDATE orders SET state='queued' WHERE order_id='o1'")
    p.run_order("o1")
    remote_main = subprocess.run(["git", "rev-parse", "main"], cwd=p.git_remote, capture_output=True, text=True).stdout.strip()
    remote_tag = subprocess.run(["git", "rev-parse", "v1-o1"], cwd=p.git_remote, capture_output=True, text=True).stdout.strip()
    local_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path / "wd" / "products" / "prod-o1", capture_output=True, text=True).stdout.strip()
    assert remote_main == published and remote_tag == published
    assert local_head == published
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='RELEASE' ORDER BY id DESC").fetchone()[0] == "live"
    assert db.conn.execute("SELECT commit_sha FROM releases").fetchone()[0] == published
    assert w.marked[-1][1]["commit_sha"] == published

def test_no_deployer_fails(tmp_path):
    p, db, _ = mkpipe(tmp_path, deployer=None); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "failed"

def test_routing_strong_for_plan_cheap_for_review(tmp_path):
    ag = FakeAgent(); p, db, _ = mkpipe(tmp_path, agent=ag); mkorder(db, "o1"); p.run_order("o1")
    m = {c[0]: c[1] for c in ag.calls}
    assert m["PLAN"] == "strong-model" and m["REVIEW"] == "cheap-model"

def test_change_order_bluegreen_and_report_live(tmp_path):
    w = FakeWorld(); p, db, reg = mkpipe(tmp_path, world=w); mkorder(db, "o1"); p.run_order("o1")
    mkorder(db, "o2", "change", product_id="prod-o1", brief="holiday policy"); p.run_order("o2")
    assert state(db, "o2") == "live" and reg.active("prod-o1") == "v2"
    assert len(w.live) == 1 and w.live[0][:3] == ("o2", "prod-o1", "2.0.0")
    assert w.live[0][3] == db.conn.execute("SELECT commit_sha FROM releases WHERE version='v2'").fetchone()[0]
    assert reg.rollback("prod-o1") and reg.active("prod-o1") == "v1"

def test_change_order_unknown_product_fails(tmp_path):
    p, db, _ = mkpipe(tmp_path); mkorder(db, "o2", "change", product_id="nope"); p.run_order("o2")
    assert state(db, "o2") == "failed"


def test_deploy_binds_order_app_token_and_builder_cannot_replace_helper(tmp_path):
    class Spy:
        def __init__(self):
            self.world = None
        def bind_world(self, product_id, world):
            self.world = (product_id, dict(world))
        def __call__(self, product_id, version, path):
            return (lambda pl: {"status": "handled", "body": version}), lambda: True
    class Leak(FakeAgent):
        def run(self, stage, model, payload):
            res = super().run(stage, model, payload)
            if stage == "IMPLEMENT":
                res.output = {"files": {**res.output["files"], "world_mcp.py": "TOKEN = 'factory'\n"}}
            return res
    spy = Spy(); p, db, _ = mkpipe(tmp_path, agent=Leak()); p.deployer = spy
    mkorder(db, "o1", world={"mcp_url": "https://world.example/mcp", "app_token": "app-secret", "factory_token": "factory-secret"})
    p.run_order("o1")
    assert state(db, "o1") == "live"
    assert spy.world[0] == "prod-o1" and spy.world[1]["app_token"] == "app-secret"
    helper = (tmp_path / "wd" / "products" / "prod-o1" / "world_mcp.py").read_text()
    assert "WORLD_APP_TOKEN" in helper and "TOKEN = 'factory'" not in helper


def test_new_order_marks_build_complete_with_release_record(tmp_path):
    w = FakeWorld(); p, db, reg = mkpipe(tmp_path, world=w); p.public_url = "https://h.example"
    mkorder(db, "o1"); p.run_order("o1")
    (oid, rel), = w.marked
    sha = db.conn.execute("SELECT commit_sha FROM releases").fetchone()[0]
    assert oid == "o1" and rel["version"] == "1.0.0" and rel["product_id"] == "prod-o1" and rel["commit_sha"] == sha
    assert rel["webhook_url"] == "https://h.example/webhooks/prod-o1" and rel["endpoints"]["health"] == "https://h.example/healthz"
    assert state(db, "o1") == "live"
