"""Regressions for synthetic World URLs, configurable prices, and change-order lifecycle. Mocks only."""
import json

import httpx
import pytest

from harness.core.db import Db
from harness.core.registry import Registry
from harness.delivery.agents import OpenAIChatAgent, load_model_prices, redact
from harness.delivery.pipeline import BudgetExceeded, Pipeline
from harness.world.client import McpWorld, WorldError, background_world_allowed
from test_pipeline import FakeAgent, FakeExaminer, FakeWorld, mkorder, mkpipe, state


SECRET = "sk-live-secret-VALUE"
FACTORY = "factory-token-SECRET"


def test_synthetic_mcp_url_does_not_open_a_world_session(tmp_path):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(500)

    def factory(payload):
        raise AssertionError("synthetic World URL must not construct McpWorld")

    p, db, _ = mkpipe(tmp_path)
    p.world_factory = factory
    mkorder(db, "check-1", world={"mcp_url": "check-mcp_url", "factory_token": FACTORY, "app_token": "app"},
            client_name="Contract check shop")
    p.run_order("check-1")
    assert state(db, "check-1") == "failed"
    assert calls["n"] == 0
    detail = db.conn.execute("SELECT detail FROM audit_events WHERE ref='check-1' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "not https" in detail and FACTORY not in detail
    world = McpWorld("check-mcp_url", FACTORY, client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
    with pytest.raises(WorldError, match="not http"):
        world.view()
    assert calls["n"] == 0


def test_https_world_url_still_runs_discovery(tmp_path):
    seen = []

    class Tracking(FakeWorld):
        def brief(self, oid):
            seen.append(oid)
            return super().brief(oid)

    p, db, _ = mkpipe(tmp_path, world=Tracking())
    mkorder(db, "larkspur-order-1", world={"mcp_url": "https://simhours.example/api/mcp", "factory_token": FACTORY, "app_token": "app"})
    p.run_order("larkspur-order-1")
    assert seen == ["larkspur-order-1"] and state(db, "larkspur-order-1") == "live"
    assert background_world_allowed({"world": {"mcp_url": "https://simhours.example/api/mcp"}})


def test_configured_model_price_can_fit_the_run_budget():
    prices = load_model_prices('{"deepseek/deepseek-chat":{"input_per_mtok":0.14,"output_per_mtok":0.28}}')
    agent = OpenAIChatAgent("https://openrouter.ai/api/v1", SECRET, prices=prices)
    payload = {"mold": "x" * 100}
    assert agent.price_known("deepseek/deepseek-chat")
    assert agent.estimate("ANALYSE", "deepseek/deepseek-chat", payload) < 0.50
    unknown = OpenAIChatAgent("https://openrouter.ai/api/v1", SECRET)
    assert unknown.estimate("ANALYSE", "deepseek/deepseek-chat", payload) > 0.50


def test_unknown_model_keeps_the_pessimistic_fallback():
    prices = load_model_prices('{"known-model":[0.2,0.4]}')
    agent = OpenAIChatAgent("https://openrouter.ai/api/v1", SECRET, prices=prices)
    assert agent.price_known("known-model") and not agent.price_known("mystery-model")
    assert agent.estimate("IMPLEMENT", "mystery-model", {"x": 1}) > agent.estimate("IMPLEMENT", "known-model", {"x": 1})
    assert agent.reservation_parts("mystery-model", {"x": 1})["basis"] == "placeholder"
    assert agent.reservation_parts("known-model", {"x": 1})["basis"] == "table"


def test_budget_below_minimum_reservation_makes_no_provider_request(tmp_path):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"summary":"s","components":["a"]}'}}]}, request=req)

    agent = OpenAIChatAgent("https://openrouter.ai/api/v1", SECRET, transport=httpx.MockTransport(handler),
                            prices=load_model_prices('{"deepseek/deepseek-chat":[0.14,0.28]}'))
    p, db, _ = mkpipe(tmp_path, agent=agent, budget=0.000001)
    p._agents["o1"] = agent
    with pytest.raises(BudgetExceeded):
        p._reserve("o1", "r1", "ANALYSE", "deepseek/deepseek-chat", {"mold": "x"})
    assert calls["n"] == 0


def test_change_order_cannot_use_a_failed_or_unknown_product(tmp_path):
    p, db, reg = mkpipe(tmp_path, examiner=FakeExaminer(ok=False))
    mkorder(db, "o1")
    p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None
    mkorder(db, "o2", "change", product_id="prod-o1")
    p.run_order("o2")
    assert state(db, "o2") == "failed"
    mkorder(db, "o3", "change", product_id="missing")
    p.run_order("o3")
    assert state(db, "o3") == "failed"


def test_successful_build_allows_a_change_order(tmp_path):
    w = FakeWorld()
    p, db, reg = mkpipe(tmp_path, world=w)
    mkorder(db, "o1")
    p.run_order("o1")
    mkorder(db, "o2", "change", product_id="prod-o1", brief="holiday policy")
    p.run_order("o2")
    assert state(db, "o1") == state(db, "o2") == "live" and reg.active("prod-o1") == "v2"
    assert w.live and w.live[0][0] == "o2"


def test_new_run_id_restarts_a_failed_order():
    from fastapi.testclient import TestClient
    from harness.api.main import create_app
    from harness.core.config import Config
    from sw import headers
    import base64

    secret = "whsec_" + base64.b64encode(b"k" * 16).decode()
    runs = []
    db = Db()
    app = create_app(Config("", "", "", 0.0, "", "./workdir", 8080, secret), db, pipeline=lambda oid: runs.append(oid))
    client = TestClient(app)
    order = {"order_id": "o1", "run_id": "r1", "kind": "new_product", "client_name": "Halden", "request_text": "refunds",
             "virtual_now": "2026-12-01T00:00:00Z",
             "world": {"mcp_url": "https://w/mcp", "factory_token": "f", "app_token": "a", "expires_at": "2026-12-31T00:00:00Z"}}

    def submit(body):
        raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "submit_order", "arguments": body}}).encode()
        return client.post("/mcp", content=raw, headers=headers(secret, raw)).json()["result"]["structuredContent"]

    assert submit(order)["accepted"]
    db.conn.execute("UPDATE orders SET state='failed' WHERE order_id='o1'")
    assert submit(order)["accepted"]
    assert runs == ["o1"]
    db.conn.execute("INSERT INTO discovery_log (order_id,topic,person_id,question,answer,asked_at) VALUES (?,?,?,?,?,?)",
                    ("o1", "business_policies", "p1", "old question", "At 09:00: chatter", "t"))
    restarted = submit({**order, "run_id": "r2"})
    assert restarted["accepted"] and runs == ["o1", "o1"]
    assert db.conn.execute("SELECT state FROM orders WHERE order_id='o1'").fetchone()[0] == "queued"
    assert db.conn.execute("SELECT count(*) FROM discovery_log WHERE order_id='o1'").fetchone()[0] == 0


def test_duplicate_submit_does_not_schedule_twice():
    from fastapi.testclient import TestClient
    from harness.api.main import create_app
    from harness.core.config import Config
    from sw import headers
    import base64

    secret = "whsec_" + base64.b64encode(b"k" * 16).decode()
    runs = []
    app = create_app(Config("", "", "", 0.0, "", "./workdir", 8080, secret), Db(), pipeline=lambda oid: runs.append(oid))
    client = TestClient(app)
    order = {"order_id": "o1", "run_id": "r1", "kind": "new_product", "client_name": "Halden", "request_text": "refunds",
             "virtual_now": "2026-12-01T00:00:00Z",
             "world": {"mcp_url": "https://w/mcp", "factory_token": "f", "app_token": "a", "expires_at": "2026-12-31T00:00:00Z"}}
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "submit_order", "arguments": order}}).encode()
    assert client.post("/mcp", content=raw, headers=headers(secret, raw)).json()["result"]["structuredContent"]["accepted"]
    assert client.post("/mcp", content=raw, headers=headers(secret, raw)).json()["result"]["structuredContent"]["accepted"]
    assert runs == ["o1"]


def test_world_and_model_errors_do_not_expose_credentials():
    world = McpWorld("https://w/mcp", FACTORY, client=httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(401, json={"error": FACTORY}))), sleep=lambda s: None)
    with pytest.raises(WorldError) as err:
        world.view()
    assert FACTORY not in str(err.value)

    def boom(req):
        return httpx.Response(401, json={"error": f"bad key {SECRET}"}, request=req)

    agent = OpenAIChatAgent("https://openrouter.ai/api/v1", SECRET, transport=httpx.MockTransport(boom), sleep=lambda s: None)
    with pytest.raises(Exception) as model_err:
        agent.run("ANALYSE", "deepseek/deepseek-chat", {})
    assert SECRET not in str(model_err.value) and SECRET not in redact(str(model_err.value), SECRET)


def test_invalid_price_config_is_rejected():
    with pytest.raises(ValueError):
        load_model_prices("{")
    with pytest.raises(ValueError):
        load_model_prices('{"deepseek/deepseek-chat":[0,1]}')
