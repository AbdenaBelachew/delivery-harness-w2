import json
import threading
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from harness.delivery.agents import BadOutput, GatewayError, ModelAgent, StageResult, agent_from_gateway, redact
from harness.delivery.pipeline import BudgetExceeded
import subprocess

from test_pipeline import FakeAgent, mkorder, mkpipe, state


def per_product_remotes(p, tmp_path, *pids):
    for pid in pids:
        subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / f"{pid}.git")], check=True)
    p.git_remote = str(tmp_path / "{product_id}.git")

KEY1, KEY2 = "sk-order-one-SECRET-111", "sk-order-two-SECRET-222"
GW = lambda base="http://gw1", key=KEY1, **kw: {"base_url": base, "api_key": key, **kw}   # noqa: E731


# ---------------- per-order gateway ----------------
def test_order_gateway_builds_agent_bound_to_that_order():
    a = agent_from_gateway(GW(), None)
    assert isinstance(a, ModelAgent) and a.base_url == "http://gw1" and a.api_key == KEY1


def test_omitted_gateway_uses_environment_default_or_fails():
    d = FakeAgent()
    assert agent_from_gateway(None, d) is d and agent_from_gateway({}, d) is d
    with pytest.raises(GatewayError): agent_from_gateway(None, None)


@pytest.mark.parametrize("bad", ["str", {"base_url": "ftp://x", "api_key": "k"}, {"base_url": "http://x"}, {"api_key": "k"},
                                 GW(protocol="no_such_protocol"), GW(expires_at="not-a-date"),
                                 GW(expires_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())])
def test_invalid_gateway_rejected_without_leaking_key(bad):
    with pytest.raises(GatewayError) as e: agent_from_gateway(bad, FakeAgent())
    assert KEY1 not in str(e.value)


def test_future_expiry_ok():
    agent_from_gateway(GW(expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()), None)


def test_each_order_uses_only_its_own_gateway(tmp_path):
    agents = {}
    def agent_for(payload):
        a = agents[payload["order_id"]] = FakeAgent(); a.key = payload["model_gateway"]["api_key"]; return a
    p, db, _ = mkpipe(tmp_path); p.agent_for = agent_for; per_product_remotes(p, tmp_path, "prod-o1", "prod-o2")
    mkorder(db, "o1", model_gateway=GW(key=KEY1), run_id="r1"); mkorder(db, "o2", model_gateway=GW(base="http://gw2", key=KEY2), run_id="r2")
    ts = [threading.Thread(target=p.run_order, args=(o,)) for o in ("o1", "o2")]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert state(db, "o1") == state(db, "o2") == "live"
    assert agents["o1"] is not agents["o2"] and agents["o1"].calls and agents["o2"].calls
    assert p._agents == {} and p._examiners == {}                      # nothing outlives the run


def test_bad_gateway_fails_order_cleanly_and_audit_has_no_key(tmp_path):
    p, db, _ = mkpipe(tmp_path); p.agent_for = lambda payload: agent_from_gateway(payload.get("model_gateway"), None)
    mkorder(db, "o1", model_gateway={"base_url": "http://x", "api_key": KEY1, "protocol": "weird"})
    p.run_order("o1")
    assert state(db, "o1") == "failed"
    audit = json.dumps(db.conn.execute("SELECT kind,detail FROM audit_events").fetchall())
    assert "unsupported" in audit and KEY1 not in audit


def test_gateway_auth_failure_timeout_and_secret_redaction():
    def h401(req): return httpx.Response(401, json={"error": f"bad key {KEY1}"}, request=req)
    a = ModelAgent("http://gw", KEY1, transport=httpx.MockTransport(h401))
    with pytest.raises(RuntimeError) as e: a.run("ANALYSE", "m", {})
    assert KEY1 not in str(e.value)

    def boom(req): raise httpx.ConnectTimeout(f"timeout talking with x-api-key: {KEY1}", request=req)
    with pytest.raises(RuntimeError) as e2: ModelAgent("http://gw", KEY1, transport=httpx.MockTransport(boom)).run("ANALYSE", "m", {})
    assert KEY1 not in str(e2.value) and "ConnectTimeout" in str(e2.value)


def test_redirect_is_not_followed_and_key_stays_out_of_the_error():
    def h(req): return httpx.Response(302, headers={"location": "https://evil.example/steal"}, request=req)
    with pytest.raises(RuntimeError) as e:
        ModelAgent("http://gw", KEY1, transport=httpx.MockTransport(h)).run("ANALYSE", "m", {})
    assert KEY1 not in str(e.value) and "302" in str(e.value)


def test_model_output_validation_still_enforced():
    def h(req): return httpx.Response(200, json={"content": [{"type": "text", "text": '{"summary": 1}'}], "usage": {}})
    with pytest.raises(BadOutput): ModelAgent("http://gw", "k", transport=httpx.MockTransport(h)).run("ANALYSE", "m", {})


def test_redact_patterns():
    for t in (f"Authorization: Bearer {KEY1}", f"x-api-key: {KEY1}", "swrelay.v1.abcdef123456", "whsec_ABCDEF123456"):
        assert "SECRET" not in redact(t) and "abcdef123456" not in redact(t).lower().replace("[redacted]", "") and "ABCDEF" not in redact(t)
    assert redact("plain", None, "") == "plain"


# ---------------- per-run budget ----------------
def test_two_runs_have_independent_budgets(tmp_path):
    p, db, _ = mkpipe(tmp_path, agent=FakeAgent(cost=0.01), budget=0.05)
    per_product_remotes(p, tmp_path, "prod-o1", "prod-o2"); mkorder(db, "o1", run_id="r1"); mkorder(db, "o2", run_id="r2")
    p.run_order("o1"); p.run_order("o2")
    assert state(db, "o1") == state(db, "o2") == "live"
    assert p.spent(run_id="r1") > 0 and p.spent(run_id="r2") > 0 and p.spent() > p.budget_usd   # global total exceeds one run's budget


def test_ledger_attribution_run_order_product(tmp_path):
    p, db, _ = mkpipe(tmp_path); mkorder(db, "o1", run_id="r1"); p.run_order("o1")
    rows = db.conn.execute("SELECT DISTINCT simhours_run_id, order_id, product_id FROM stage_ledger").fetchall()
    assert rows == [("r1", "o1", "prod-o1")]


class Est(FakeAgent):
    def __init__(self, est, **kw): super().__init__(**kw); self.est = est
    def estimate(self, stage, model, payload): return self.est


def test_exhaustion_before_call_makes_no_model_request(tmp_path):
    ag = Est(0.05); p, db, _ = mkpipe(tmp_path, agent=ag, budget=0.04); mkorder(db, "o1")
    p.run_order("o1")
    assert ag.calls == [] and state(db, "o1") == "failed"


def test_exhaustion_after_call_stops_further_calls(tmp_path):
    ag = FakeAgent(cost=0.05); p, db, _ = mkpipe(tmp_path, agent=ag, budget=0.03); mkorder(db, "o1")
    p.run_order("o1")
    assert len(ag.calls) == 1 and state(db, "o1") == "failed"


def test_concurrent_reservations_cannot_overspend(tmp_path):
    p, db, _ = mkpipe(tmp_path, agent=Est(0.03), budget=0.05); mkorder(db, "o1", run_id="r1")
    p._agents["o1"] = p.agent
    ok, denied, bar = [], [], threading.Barrier(8)
    def go():
        bar.wait()
        try: p._reserve("o1", "r1", "IMPLEMENT", "m", {}); ok.append(1)  # return is (estimate, max_tokens)
        except BudgetExceeded: denied.append(1)
    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(ok) == 1 and len(denied) == 7
    p._release("o1", "r1", 0.03); assert p._reserved["r1"] == 0.0


def test_failed_calls_release_reservation_and_are_ledgered_per_retry(tmp_path):
    class Boom(Est):
        def run(self, *a): raise RuntimeError(f"upstream 500 key={KEY1}")
    ag = Boom(0.01); p, db, _ = mkpipe(tmp_path, agent=ag, budget=1.0); mkorder(db, "o1", run_id="r1")
    p.run_order("o1")
    rows = db.conn.execute("SELECT outcome,retry_count,cost_usd,error,simhours_run_id FROM stage_ledger WHERE stage='ANALYSE'").fetchall()
    assert [r[1] for r in rows] == [0, 1, 2] and all(r[0] == "error" and r[2] == 0 and r[4] == "r1" for r in rows)
    assert all(KEY1 not in (r[3] or "") for r in rows) and p._reserved.get("r1", 0.0) == 0.0


def test_small_budget_still_admits_a_call_by_capping_max_tokens(tmp_path):
    seen = {}

    def handler(req):
        seen["max_tokens"] = json.loads(req.content)["max_tokens"]
        seen["auth"] = req.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"summary":"s","components":["a"]}'}}],
                                         "usage": {"prompt_tokens": 3, "completion_tokens": 4, "cost": 0.001}}, request=req)

    from harness.delivery.agents import OpenAIChatAgent
    agent = OpenAIChatAgent("https://openrouter.ai/api/v1", "sk-fake-openrouter-value", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    assert agent.estimate("ANALYSE", "deepseek/deepseek-chat", {"mold": "x" * 100}) > 0.50
    p, db, _ = mkpipe(tmp_path, agent=agent, budget=0.50)
    mkorder(db, "o1", run_id="r1")
    p._agents["o1"] = agent
    est, capped = p._reserve("o1", "r1", "ANALYSE", "deepseek/deepseek-chat", {"mold": "x" * 100})
    assert capped is not None and capped < agent.max_tokens and est <= 0.50
    p._release("o1", "r1", est)
    out = p._model_stage("o1", "prod-o1", "ANALYSE", "r1", {"mold": "x" * 100})
    assert out["summary"] == "s" and seen["max_tokens"] == capped
    assert seen["auth"] == "Bearer sk-fake-openrouter-value"
    assert p._pend[("o1", "ANALYSE")][1].cost_usd == 0.001


def test_budget_too_small_for_minimum_completion_makes_no_request(tmp_path):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"summary":"s","components":["a"]}'}}]}, request=req)

    from harness.delivery.agents import OpenAIChatAgent
    from harness.delivery.pipeline import BudgetExceeded
    agent = OpenAIChatAgent("https://openrouter.ai/api/v1", "sk-fake-openrouter-value", transport=httpx.MockTransport(handler))
    p, db, _ = mkpipe(tmp_path, agent=agent, budget=0.001)
    p._agents["o1"] = agent
    with pytest.raises(BudgetExceeded):
        p._reserve("o1", "r1", "ANALYSE", "deepseek/deepseek-chat", {"mold": "x"})
    assert calls["n"] == 0


def test_missing_pricing_is_unknown_not_zero_and_estimate_is_pessimistic():
    a = ModelAgent("http://gw", "k", prices={"default": (15.0, 75.0), "known": (1.0, 5.0)})
    assert a.price_known("known") and not a.price_known("mystery")
    assert a.estimate("IMPLEMENT", "mystery", {"x": 1}) > a.estimate("IMPLEMENT", "known", {"x": 1}) > 0
