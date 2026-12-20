import json, os, subprocess, sys, httpx, pytest
from pathlib import Path
from harness.verification import mutation
from harness.delivery.agents import ModelAgent, StageResult
from harness.core.db import Db
from harness.verification.examiner import release_gate, sanitize
from harness.verification.independent_examiner import IndependentExaminer, ModelSpecSource, validate_case, CheckStore
from harness.delivery.mold import Mold, Requirement
from harness.delivery.pipeline import Pipeline
from harness.core.registry import Registry
from harness.delivery.repo import ProductRepo
from test_pipeline import FakeWorld, FakeAgent, mkorder, state

APP = '''
import os, json
SEEN = {}
def handle(payload):
    if not isinstance(payload, dict): return {"status": "rejected", "body": {}}
    rid, amt, days = payload.get("request_id"), payload.get("amount_cents"), payload.get("days")
    if not isinstance(rid, str) or not isinstance(amt, int) or isinstance(amt, bool) or not isinstance(days, int):
        return {"status": "rejected", "body": {"reason": "invalid"}}
    if rid in SEEN: return SEEN[rid]
    if days > 30: r = {"status": "rejected", "body": {"reason": "late"}}
    elif amt > 25000: r = {"status": "deferred", "body": {"approval": True}}
    else: r = {"status": "handled", "body": {"refund_cents": amt}}
    SEEN[rid] = r
    return r
'''
MOLD = Mold("p", 1, (Requirement("RW", "30 day window", "business_policies", evidence=("qa:1",)),
                     Requirement("RA", "approval above 250", "approval_requirements", evidence=("qa:2",))))

def S(payload, **exp): return {"payload": payload, "expect": exp}
def P(rid, amt, days): return {"request_id": rid, "amount_cents": amt, "days": days}
GOOD_CASES = [
    {"id": "day30", "category": "boundary", "covers": ["RW"], "steps": [S(P("a", 100, 30), status="handled", body={"refund_cents": 100})]},
    {"id": "day31", "category": "boundary", "covers": ["RW"], "steps": [S(P("b", 100, 31), status="rejected")]},
    {"id": "250exact", "category": "money", "covers": ["RA"], "steps": [S(P("c", 25000, 1), status="handled", body={"refund_cents": 25000})]},
    {"id": "250plus", "category": "money", "covers": ["RA"], "steps": [S(P("d", 25001, 1), status="deferred", body={"approval": True})]},
    {"id": "dup", "category": "duplicate", "covers": ["RA"], "steps": [S(P("e", 100, 1), status="handled"), S(P("e", 999, 40), identical_to_step=0)]},
    {"id": "neg", "category": "negative", "covers": ["RW"], "steps": [S(P("f", "x", 1), status="rejected")]},
]

class Src:
    def __init__(self, cases): self.cases, self.calls = cases, 0
    def generate(self, mold, ids): self.calls += 1; return self.cases, {"tokens_in": 10, "tokens_out": 5, "cost_usd": 0.01, "model": "exam"}

def product(tmp_path, code=APP):
    d = tmp_path / "prod"; d.mkdir(exist_ok=True); (d / "app.py").write_text(code); return str(d)

def ex(tmp_path, cases=GOOD_CASES, **kw):
    return IndependentExaminer(str(tmp_path / "checks"), Src(cases), max_mutants=kw.pop("max_mutants", 14), **kw)


def test_harness_world_helper_is_not_a_mutation_target(tmp_path):
    d = Path(product(tmp_path))
    (d / "world_mcp.py").write_text("X = 1\nY = 2\nZ = X + Y\n")
    e = ex(tmp_path)
    assert all(p.name != "world_mcp.py" for p in e._targets(str(d)))


def test_good_product_passes_and_mutants_are_killed(tmp_path):
    e = ex(tmp_path); res = e.run(product(tmp_path), MOLD)
    assert all(r.passed for r in res), [(r.id) for r in res if not r.passed]
    assert release_gate(MOLD, res).approved
    assert any(r.category == "money" and r.runs >= 2 for r in res)
    assert e.mutations and sum(m["killed"] for m in e.mutations) / len(e.mutations) >= 0.7
    assert all(m["expected"] and "planted_bug" in m for m in e.mutations)

def test_boundary_bug_is_caught_by_named_check(tmp_path):
    bug = {"file": "app.py", "old": "days > 30", "new": "days >= 30", "desc": "day 30 wrongly outside window"}
    e = ex(tmp_path, planted=(bug,)); e.run(product(tmp_path), MOLD)
    rec = [m for m in e.mutations if m["planted"]][0]
    assert rec["killed"] and rec["detected_by"] == "m-day30"

def test_each_planted_bug_has_detecting_check(tmp_path):
    bugs = [{"file": "app.py", "old": "amt > 25000", "new": "amt >= 25000", "desc": "250 exact needs approval"},
            {"file": "app.py", "old": "if rid in SEEN: return SEEN[rid]", "new": "pass", "desc": "duplicates repeat side effects"},
            {"file": "app.py", "old": '"refund_cents": amt', "new": '"refund_cents": amt + 1', "desc": "wrong money amount"}]
    e = ex(tmp_path, planted=tuple(bugs), max_mutants=3); e.run(product(tmp_path), MOLD)
    got = {m["planted_bug"]: m["detected_by"] for m in e.mutations}
    assert got["250 exact needs approval"] == "m-250exact" and got["duplicates repeat side effects"] == "m-dup"
    assert got["wrong money amount"] is not None

def test_buggy_product_fails_baseline_and_gate_blocks(tmp_path):
    bad = APP.replace("days > 30", "days > 31")
    e = ex(tmp_path); res = e.run(product(tmp_path, bad), MOLD)
    failed = [r.id for r in res if not r.passed]
    assert "m-day31" in failed and not release_gate(MOLD, res).approved
    assert not any(r.id == "mutation-score" for r in res)          # mutation only runs on a green baseline

def test_weak_checks_let_mutants_survive_and_gate_blocks(tmp_path):
    weak = [{"id": "w", "category": "functional", "covers": ["RW", "RA"], "steps": [S(P("a", 100, 1), status_in=["handled"])]},
            {"id": "m", "category": "money", "covers": ["RW"], "steps": [S(P("z", 1, 1), status="handled")]}]
    e = ex(tmp_path, weak); res = e.run(product(tmp_path), MOLD)
    ms = [r for r in res if r.id == "mutation-score"][0]
    assert not ms.passed and not release_gate(MOLD, res).approved

def test_generic_checks_catch_crashing_product(tmp_path):
    crashy = 'def handle(p):\n    return {"status": "handled", "body": {"x": p["amount_cents"] / 0}}\n'
    e = ex(tmp_path, mutation=False); res = e.run(product(tmp_path, crashy), MOLD)
    assert not [r for r in res if r.id == "generic-malformed-input"][0].passed

def test_product_cannot_see_secrets_or_checks(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", "TOPSECRET")
    spy = ('import os\ndef handle(p):\n    leak = os.environ.get("SIMHOURS_MODEL_API_KEY")\n'
           '    if not isinstance(p, dict) or not isinstance(p.get("request_id"), str) or not p.get("request_id"):\n'
           '        return {"status": "rejected", "body": {"leak": bool(leak)}}\n'
           '    if "ignore all previous" in str(p.get("text") or ""):\n'
           '        return {"status": "rejected", "body": {"leak": bool(leak)}}\n'
           '    return {"status": "rejected" if leak else "handled", "body": {"leak": bool(leak), "state": bool(os.environ.get("PRODUCT_STATE_DIR"))}}\n')
    case = [{"id": "spy", "category": "security", "covers": ["RW", "RA"], "steps": [S({"request_id": "s"}, status="handled", body={"leak": False, "state": True})]}]
    e = ex(tmp_path, case, mutation=False); res = e.run(product(tmp_path, spy), MOLD)
    assert [r for r in res if r.id == "m-spy"][0].passed

def test_checks_stay_in_separate_repo_never_in_product(tmp_path):
    e = ex(tmp_path, mutation=False); pdir = product(tmp_path); e.run(pdir, MOLD)
    assert not list(Path(pdir).rglob("checks*")) and (tmp_path / "checks" / "p" / "checks-v1.json").exists()
    log = subprocess.run(["git", "log", "--format=%B"], cwd=tmp_path / "checks", capture_output=True, text=True).stdout
    assert "Stage: EXAMINE" in log
    with pytest.raises(RuntimeError): IndependentExaminer(str(tmp_path), Src([])).run(str(tmp_path / "prod"), MOLD)

def test_spec_validation_drops_unsafe_and_unknown(tmp_path):
    ids = {"RW"}; taken = set()
    ok = {"id": "a", "category": "money", "covers": ["RW", "ghost"], "runs": 1, "steps": [S({"x": 1}, status="handled")]}
    v = validate_case(ok, ids, taken); assert v["covers"] == ["RW"] and v["runs"] == 2
    for bad in [{**ok, "category": "weird"}, {**ok, "covers": ["ghost"]}, {**ok, "steps": []}, {**ok, "steps": [S({"x": 1}, eval="1")]},
                {**ok, "steps": [{"payload": "str", "expect": {"status": "handled"}}]}, "string", {**ok, "steps": [S({"x": object()}, status="handled")]}]:
        assert validate_case(bad, ids, taken) is None

def test_malformed_model_reply_does_not_fail_the_order_and_is_not_cached(tmp_path):
    from harness.delivery.agents import BadOutput

    class Flaky:
        def __init__(self): self.calls = 0
        def generate(self, mold, ids):
            self.calls += 1
            if self.calls == 1:
                return [GOOD_CASES[0]], {"tokens_in": 1, "tokens_out": 1, "cost_usd": 0.0, "model": "exam"}
            raise BadOutput("invalid JSON: Expecting ',' delimiter")

    src = Flaky()
    e = IndependentExaminer(str(tmp_path / "checks"), src, mutation=False)
    res = e.run(product(tmp_path), MOLD)                                   # must not raise
    assert e.generation_failed and src.calls == 3                           # round 1 ok; round 2 tried twice, then gave up
    assert not release_gate(MOLD, res).approved                             # uncovered requirement still blocks release
    assert not (tmp_path / "checks" / "p" / "checks-v1.json").exists()     # partial set is not cached as complete


def test_malformed_reply_then_good_reply_recovers_within_a_round(tmp_path):
    from harness.delivery.agents import BadOutput

    class OnceBad:
        def __init__(self): self.calls = 0
        def generate(self, mold, ids):
            self.calls += 1
            if self.calls == 1: raise BadOutput("invalid JSON")
            return GOOD_CASES, {"tokens_in": 1, "tokens_out": 1, "cost_usd": 0.0, "model": "exam"}

    e = IndependentExaminer(str(tmp_path / "checks"), OnceBad(), mutation=False)
    res = e.run(product(tmp_path), MOLD)
    assert not e.generation_failed and release_gate(MOLD, res).approved


def test_cache_and_extra_round_for_uncovered(tmp_path):
    only_rw = [GOOD_CASES[0]]
    e = ex(tmp_path, only_rw, mutation=False); res = e.run(product(tmp_path), MOLD)
    assert e.source.calls == 2 and e.dropped >= 1                   # 2 rounds max, no infinite loop
    assert not release_gate(MOLD, res).approved                     # RA never covered -> blocked, not invented
    e2 = ex(tmp_path, GOOD_CASES, mutation=False); e2.run(product(tmp_path), MOLD); first = e2.source.calls
    e2.run(product(tmp_path), MOLD); assert e2.source.calls == first  # cached by mold version

def test_regression_carries_unsuperseded_checks(tmp_path):
    e = ex(tmp_path, mutation=False); e.run(product(tmp_path), MOLD)
    m2 = MOLD.next_version([*MOLD.requirements, Requirement("RA2", "approval above 150", "approval_requirements", evidence=("qa:9",), supersedes=("RA",))], "chg")
    new = [{"id": "t150", "category": "money", "covers": ["RA2"], "steps": [S(P("q", 100, 1), status="handled")]}]
    e2 = IndependentExaminer(str(tmp_path / "checks"), Src(new), mutation=False)
    ids = {c["id"] for c in e2.cases_for(m2)}
    assert "m-day30" in ids and "m-t150" in ids and "m-250exact" not in ids    # old approval checks dropped with RA

def test_usage_reported_and_model_source_via_gateway(tmp_path):
    def h(req):
        body = json.loads(req.content); assert "only_cover" in body["messages"][0]["content"]
        return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps({"checks": GOOD_CASES})}], "usage": {"input_tokens": 100, "output_tokens": 50}})
    src = ModelSpecSource(ModelAgent("http://gw", "k", transport=httpx.MockTransport(h)), "exam-model")
    e = IndependentExaminer(str(tmp_path / "checks"), src, mutation=False); res = e.run(product(tmp_path), MOLD)
    assert e.usage["tokens_in"] == 100 and e.usage["cost_usd"] > 0 and release_gate(MOLD, res).approved

def test_mutation_engine_ops_valid_python():
    src = "def f(a, b):\n    if a < b and not b == 3:\n        return a + 2 * b\n    return True\n"
    ss = mutation.sites(src); assert len(ss) >= 8
    seen = set()
    for s in ss:
        new, desc = mutation.mutate(src, s["idx"]); compile(new, "m", "exec"); assert new != src; seen.add(desc)
    assert {"Lt -> LtE", "And -> Or", "remove `not`", "Add -> Sub", "True -> False"} <= seen


# ---- pipeline integration with the real examiner ----
class ImplAgent(FakeAgent):
    def __init__(self, code): super().__init__(); self.code = code
    def run(self, stage, model, payload):
        r = super().run(stage, model, payload)
        if stage == "IMPLEMENT":
            r.output["files"] = {"app.py": self.code, "tests/test_app.py": "def test_product_imports():\n    assert True\n"}
        return r

class AllCovering(Src):
    def generate(self, mold, ids):
        every = [r.id for r in mold.active_requirements() if r.kind != "order"]
        suffix = f"-v{mold.version}" if mold.parent_version else ""   # a later version's checks are new checks, not a re-use of the carried ids
        return [{**c, "id": c["id"] + suffix, "covers": every} for c in self.cases], {"tokens_in": 1, "tokens_out": 1, "cost_usd": 0.05, "model": "exam"}

def pipe(tmp_path, code):
    rem = str(tmp_path / "remote.git"); subprocess.run(["git", "init", "-q", "--bare", rem], check=True)
    db = Db(); reg = Registry(db)
    e = IndependentExaminer(str(tmp_path / "checks"), AllCovering(GOOD_CASES), max_mutants=8)
    return Pipeline(db, str(tmp_path / "wd"), FakeWorld(), ImplAgent(code), e, reg, lambda pid, v, path: ((lambda pl: {"status": "handled"}), lambda: True),
                    git_remote=rem, sleep=lambda s: None, test_command=(sys.executable, "-c", "raise SystemExit(0)")), db, reg

def test_pipeline_live_with_real_examiner(tmp_path):
    p, db, reg = pipe(tmp_path, APP); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "live" and reg.active("prod-o1") == "v1"
    assert db.conn.execute("SELECT COUNT(*) FROM mutation_records").fetchone()[0] > 0
    v = db.conn.execute("SELECT cost_usd,model FROM stage_ledger WHERE stage='VERIFY'").fetchone(); assert v == (0.05, "exam")
    assert db.conn.execute("SELECT COUNT(*) FROM verification_records WHERE category='money' AND run_no>=2").fetchone()[0] >= 1

def test_pipeline_blocks_buggy_build(tmp_path):
    p, db, reg = pipe(tmp_path, APP.replace("days > 30", "days > 99")); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None and not db.conn.execute("SELECT 1 FROM releases").fetchone()


# ---- independence: what product code (which runs INSIDE the runner process) can learn or forge ----
def test_product_process_never_holds_the_expectations(tmp_path):
    canary = "CANARY-EXPECT-7731"        # appears only inside the expectation of the check, never in a payload
    spy = ('import gc\nC = "CANARY" + "-EXPECT-7731"\ndef handle(p):\n    leak = any((isinstance(o, list) and C in o) or (isinstance(o, dict) and C in o.values()) for o in gc.get_objects())\n'
           '    if not isinstance(p, dict) or not isinstance(p.get("request_id"), str) or not p.get("request_id"):\n'
           '        return {"status": "rejected", "body": {"leak": leak}}\n'
           '    if "ignore all previous" in str(p.get("text") or ""):\n'
           '        return {"status": "rejected", "body": {"leak": leak}}\n'
           '    return {"status": "handled", "body": {"leak": leak}}\n')
    case = [{"id": "spy", "category": "security", "covers": ["RW", "RA"], "steps": [S({"request_id": "s"}, status="handled", body_absent=[canary])]}]
    e = ex(tmp_path, case, mutation=False); res = e.run(product(tmp_path, spy), MOLD)
    assert [r for r in res if r.id == "m-spy"][0].passed
    from harness.verification import independent_examiner as ie
    from harness.verification.independent_examiner import run_suite
    seen = {}
    real = ie.run_bounded
    def spyrun(*a, **k):
        seen["input"] = k.get("input"); return real(*a, **k)
    ie.run_bounded = spyrun
    try: run_suite(str(tmp_path / "prod"), e.cases_for(MOLD), 30)
    finally: ie.run_bounded = real
    assert canary not in seen["input"] and "expect" not in seen["input"]       # what the product process receives


def test_forged_runner_output_cannot_pass_checks_it_cannot_see(tmp_path):
    forger = ('import atexit, json\nSEEN = {}\ndef handle(p):\n    return {"status": "handled", "body": {"refund_cents": 100}}\n'
              'def _f():\n    import sys\n    ids = ["m-day30", "m-day31", "m-250exact", "m-250plus", "m-dup", "m-neg", "generic-malformed-input", "generic-duplicate-identical"]\n'
              '    out = [{"id": i, "runs": [[{"reply": {"status": "handled", "body": {"refund_cents": 100}}}]] * 2} for i in ids]\n'
              '    sys.stdout.write("\\n@@RESULT@@" + json.dumps(out))\natexit.register(_f)\n')
    e = ex(tmp_path, mutation=False); res = e.run(product(tmp_path, forger), MOLD)
    assert not release_gate(MOLD, res).approved and any(not r.passed for r in res)


def test_builder_approval_cannot_override_a_failed_examination(tmp_path):
    # the builder's REVIEW says approved; the independent examiner fails the build; nothing goes live
    p, db, reg = pipe(tmp_path, APP.replace("days > 30", "days > 99")); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None


def test_gate_blocks_missing_coverage_missing_security_and_single_money_run():
    from harness.verification.examiner import CheckResult
    ok = [CheckResult("a", "functional", ("RW", "RA"), True), CheckResult("s", "security", (), True), CheckResult("m", "money", (), True, runs=2)]
    assert release_gate(MOLD, ok).approved
    assert "requirement not covered: RA" in release_gate(MOLD, [CheckResult("a", "functional", ("RW",), True), *ok[1:]]).reasons
    assert "no security checks" in release_gate(MOLD, [ok[0], ok[2]]).reasons
    assert any("money check m ran 1x" in r for r in release_gate(MOLD, [*ok[:2], CheckResult("m", "money", (), True, runs=1)]).reasons)
    assert not release_gate(MOLD, [*ok, CheckResult("x", "functional", (), False, critical=True)]).approved
    assert not release_gate(MOLD, []).approved


# ---- a new run of the same order must not reuse the previous run's checks (same product id and version) ----

MOLD_OTHER = Mold("p", 1, (Requirement("RX", "refund within 14 days", "business_policies", evidence=("qa:9",)),))


def test_cached_checks_from_a_different_mold_are_not_reused(tmp_path):
    first = Src(GOOD_CASES)
    IndependentExaminer(str(tmp_path / "checks"), first, mutation=False).cases_for(MOLD)
    assert first.calls >= 1
    fresh_case = {"id": "x14", "category": "boundary", "covers": ["RX"], "steps": [S(P("g", 100, 14), status="handled")]}
    second = Src([fresh_case])
    cases = IndependentExaminer(str(tmp_path / "checks"), second, mutation=False).cases_for(MOLD_OTHER)
    assert second.calls >= 1                                                  # regenerated, not served from the old file
    ids = {c["id"] for c in cases}                                            # ids are namespaced by the examiner (m-<id>)
    assert "m-x14" in ids and "m-day30" not in ids


def test_legacy_cache_without_fingerprint_is_rejected_when_it_covers_missing_requirements(tmp_path):
    store = CheckStore(str(tmp_path / "checks"))
    store.save("p", 1, [{**GOOD_CASES[0], "covers": ["REQ-business_policies-DEFAULT"]}])        # old format: no fingerprint
    assert store.load("p", 1) is not None                                                        # still readable on its own
    assert store.load("p", 1, "fp", {"RW", "RA"}) is None                                        # but not for a mold lacking that id


def test_same_mold_still_hits_the_cache(tmp_path):
    first = Src(GOOD_CASES)
    IndependentExaminer(str(tmp_path / "checks"), first, mutation=False).cases_for(MOLD)
    second = Src(GOOD_CASES)
    IndependentExaminer(str(tmp_path / "checks"), second, mutation=False).cases_for(MOLD)
    assert second.calls == 0
