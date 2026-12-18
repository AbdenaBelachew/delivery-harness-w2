"""Regression coverage for the contract-check loop, provider failures, and the per-run budget.

Duplicate webhooks and deliver idempotency stay in tests/test_webhook_security.py and tests/test_core.py.
"""
import json
import time

import httpx
import pytest

from harness.core.db import Db
from harness.core.registry import Registry
from harness.delivery.agents import ProviderError
from harness.delivery.pipeline import BudgetExceeded, Pipeline
from harness.product.builtin import RefundDeskProduct
from harness.world.client import McpWorld, WorldError


class Door:
    def __init__(self):
        self.built = []
        self.tools = []

    def list_tools(self):
        self.tools.append("list")
        return []

    def brief(self, oid):
        return {"people": [{"id": "sam", "role": "owner"}]}

    def ask(self, oid, pid, q):
        raise AssertionError("contract probe must not ask a persona")

    def mark_build_complete(self, oid, rel):
        self.built.append(oid)
        return {"seq": 1}

    def call_tool(self, name, args=None):
        raise AssertionError(name)


def _queue(db, oid, client):
    body = {"order_id": oid, "kind": "new", "client_name": client, "request_text": "refunds",
            "world": {"mcp_url": "https://simhours.10academy.org/api/mcp", "factory_token": "f", "app_token": "a"}}
    db.conn.execute(
        "INSERT INTO orders (order_id,kind,state,payload,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        (oid, "new", "queued", json.dumps(body), "t", "t"))
    db.conn.commit()


def test_contract_probe_does_not_ask_and_finishes_quickly(tmp_path):
    db, door = Db(str(tmp_path / "h.sqlite3")), Door()
    prod = RefundDeskProduct(db, Registry(db), "", world_for=lambda payload: door, desk_root=str(tmp_path / "p"))
    _queue(db, "check-order-1", "Contract check shop")
    t0 = time.monotonic()
    prod.run_order("check-order-1")
    assert time.monotonic() - t0 < 2
    assert door.built == ["check-order-1"]
    state = db.conn.execute("SELECT state FROM orders WHERE order_id='check-order-1'").fetchone()[0]
    assert state == "live"
    asked = db.conn.execute("SELECT COUNT(*) FROM discovery_log WHERE person_id='sam'").fetchone()[0]
    assert asked == 0


def test_halden_is_not_treated_as_a_contract_probe(tmp_path):
    asked = []

    class Halden(Door):
        def ask(self, oid, pid, q):
            asked.append(q)
            return f"Customers have 30 days from delivery for this: {q[:40]}"

    db, door = Db(str(tmp_path / "h.sqlite3")), Halden()
    prod = RefundDeskProduct(db, Registry(db), "", world_for=lambda payload: door, desk_root=str(tmp_path / "p"))
    _queue(db, "halden-1", "Halden Trail")
    prod.run_order("halden-1")
    assert asked and door.built == ["halden-1"]


def test_non_http_world_url_fails_before_any_request():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(200, json={})

    world = McpWorld("check-mcp_url", "factory-token", client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
    with pytest.raises(WorldError, match="not http"):
        world.view()
    assert calls["n"] == 0


def test_failed_model_call_is_not_usage_and_does_not_pay(tmp_path):
    paid = []

    class Agent:
        def estimate(self, stage, model, payload):
            return 0.01

        def run(self, stage, model, payload):
            raise ProviderError("invalid_api_key", 401, "openai_chat", model, "rejected", "trace-1")

        def pay(self, amount):
            paid.append(amount)

    db = Db(str(tmp_path / "h.sqlite3"))
    pipe = Pipeline(db, str(tmp_path), None, Agent(), None, Registry(db), budget_usd=1.0, sleep=lambda s: None)
    with pytest.raises(RuntimeError, match="invalid_api_key"):
        pipe._model_stage("o1", "p", "ANALYSE", "run-1", {"x": 1})
    rows = db.conn.execute("SELECT outcome, cost_usd, error FROM stage_ledger").fetchall()
    assert paid == [] and len(rows) == 1
    assert rows[0][0] == "error" and rows[0][1] == 0.0 and "invalid_api_key" in rows[0][2] and "http 401" in rows[0][2]


def test_per_run_budget_blocks_the_model_call(tmp_path):
    called = []

    class Agent:
        def estimate(self, stage, model, payload):
            return 2.0

        def run(self, stage, model, payload):
            called.append(model)

    db = Db(str(tmp_path / "h.sqlite3"))
    pipe = Pipeline(db, str(tmp_path), None, Agent(), None, Registry(db), budget_usd=0.50, sleep=lambda s: None)
    with pytest.raises(BudgetExceeded):
        pipe._model_stage("o1", "p", "ANALYSE", "run-1", {})
    assert called == []
