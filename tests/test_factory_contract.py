"""Factory Contract v1 front-door, release, and relay regressions. Mocks only; no live Sim Hours traffic."""
import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from harness.api.main import create_app
from harness.core.config import Config
from harness.core.db import Db
from harness.world.client import McpWorld, https_endpoints, https_url, release_urls
from sw import headers
from test_pipeline import FakeWorld, mkorder, mkpipe, state

S = "whsec_" + base64.b64encode(b"k" * 16).decode()
CFG = Config("", "", "", 0.0, "", "./workdir", 8080, S)
WORLD = {
    "mcp_url": "https://w/mcp",
    "factory_token": "factory-secret",
    "app_token": "app-secret",
    "expires_at": "2026-12-31T00:00:00Z",
    "webhook_secret": S,
    "inbound_url": "https://w/inbound",
    "inbound_secret": "inbound-secret",
}
ORDER = {
    "order_id": "o1",
    "run_id": "r1",
    "kind": "new_product",
    "client_name": "Halden",
    "request_text": "refunds",
    "world": WORLD,
    "virtual_now": "2026-12-01T00:00:00Z",
}


def rpc(c, method, params=None):
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
    return c.post("/mcp", content=raw, headers=headers(S, raw))


def call(c, name, args=None):
    r = rpc(c, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


@pytest.fixture
def env():
    runs = []
    app = create_app(CFG, Db(), pipeline=lambda oid: runs.append(oid))
    return TestClient(app), runs


def test_complete_valid_submit_order(env):
    c, runs = env
    out = call(c, "submit_order", ORDER)["structuredContent"]
    assert out == {"accepted": True, "product_id": "prod-o1", "message": "order accepted"}
    assert runs == ["o1"]
    assert "factory-secret" not in json.dumps(out) and "app-secret" not in json.dumps(out)


def test_world_with_only_official_required_fields_is_accepted(env):
    c, runs = env
    world = {k: WORLD[k] for k in ("mcp_url", "factory_token", "app_token", "expires_at")}
    out = call(c, "submit_order", {**ORDER, "world": world, "model_gateway": {"base_url": "https://openrouter.ai/api/v1"}})
    assert out["structuredContent"]["accepted"] and runs == ["o1"]


def test_submit_order_preserves_original_payload():
    db = Db()
    app = create_app(CFG, db, pipeline=lambda oid: None)
    c = TestClient(app)
    body = {**ORDER, "model_gateway": {"base_url": "https://example.invalid", "api_key": "model-secret"}}
    call(c, "submit_order", body)
    stored = json.loads(db.conn.execute("SELECT payload FROM orders WHERE order_id='o1'").fetchone()[0])
    assert stored["run_id"] == "r1" and stored["request_text"] == "refunds"
    assert stored["world"]["factory_token"] == "factory-secret"
    assert stored["model_gateway"]["api_key"] == "model-secret"


@pytest.mark.parametrize("missing", ["run_id", "client_name", "world", "virtual_now", "request_text"])
def test_submit_order_rejects_missing_required_fields(env, missing):
    c, runs = env
    body = dict(ORDER)
    body.pop(missing)
    result = call(c, "submit_order", body)
    assert result["isError"]
    assert runs == []
    text = json.dumps(result)
    assert "factory-secret" not in text and "app-secret" not in text


def test_submit_order_rejects_invalid_world_object(env):
    c, runs = env
    assert call(c, "submit_order", {**ORDER, "world": "nope"})["isError"]
    assert call(c, "submit_order", {**ORDER, "world": {"mcp_url": "https://w/mcp"}})["isError"]
    assert runs == []


def test_submit_order_rejects_invalid_kind_and_change_without_product(env):
    c, runs = env
    assert call(c, "submit_order", {**ORDER, "kind": "new"})["isError"]
    assert call(c, "submit_order", {**ORDER, "kind": "change"})["isError"]
    assert runs == []
    accepted = call(c, "submit_order", {**ORDER, "order_id": "o-change", "kind": "change", "product_id": "prod-o1"})
    assert accepted["structuredContent"]["accepted"] and runs == ["o-change"]


def test_duplicate_submit_order_does_not_rerun_pipeline(env):
    c, runs = env
    a = call(c, "submit_order", ORDER)["structuredContent"]
    b = call(c, "submit_order", {**ORDER, "request_text": "changed"})["structuredContent"]
    assert a == b and runs == ["o1"]


def test_submit_order_schema_matches_factory_v1(env):
    schema = {t["name"]: t["inputSchema"] for t in rpc(env[0], "tools/list").json()["result"]["tools"]}["submit_order"]
    assert schema["required"] == ["order_id", "run_id", "kind", "client_name", "request_text", "world", "virtual_now"]
    assert set(schema["properties"]["world"]["required"]) == {"mcp_url", "factory_token", "app_token", "expires_at"}
    assert schema["properties"]["kind"]["enum"] == ["new_product", "change"]


def test_https_helpers_omit_invalid_urls():
    assert https_url("http://h.example/healthz") == ""
    assert https_url("https://h.example/healthz") == "https://h.example/healthz"
    assert https_endpoints({"health": "http://x", "hook": "https://h.example/h"}) == {"hook": "https://h.example/h"}
    assert release_urls("http://h.example", "p") == ("", {})
    assert release_urls("https://h.example", "p") == ("https://h.example/webhooks/p", {"health": "https://h.example/healthz"})


def test_mark_build_complete_release_schema_omits_non_https_and_digest(tmp_path):
    w = FakeWorld(); p, db, _ = mkpipe(tmp_path, world=w)
    p.public_url = "http://insecure.example"
    mkorder(db, "o1"); p.run_order("o1")
    (oid, rel), = w.marked
    assert oid == "o1" and rel["product_id"] == "prod-o1" and rel["version"] == "1.0.0"
    assert rel["commit_sha"] == db.conn.execute("SELECT commit_sha FROM releases").fetchone()[0]
    assert "webhook_url" not in rel and "endpoints" not in rel and "image_digest" not in rel
    assert "repo_url" not in rel  # local bare remote is not an HTTPS URL
    assert state(db, "o1") == "live"


def test_mark_build_complete_includes_https_endpoints(tmp_path):
    w = FakeWorld(); p, db, _ = mkpipe(tmp_path, world=w)
    p.public_url = "https://h.example"
    mkorder(db, "o1"); p.run_order("o1")
    rel = w.marked[0][1]
    assert rel["webhook_url"] == "https://h.example/webhooks/prod-o1"
    assert rel["endpoints"] == {"health": "https://h.example/healthz"}
    assert "image_digest" not in rel


def test_report_change_live_sends_endpoints_only_when_https(tmp_path):
    w = FakeWorld(); p, db, _ = mkpipe(tmp_path, world=w)
    mkorder(db, "o1"); p.run_order("o1")
    mkorder(db, "o2", "change", product_id="prod-o1", brief="holiday policy"); p.run_order("o2")
    assert w.live[0][4] is None

    w2 = FakeWorld(); p2, db2, _ = mkpipe(tmp_path / "b", world=w2)
    p2.public_url = "https://h.example"
    mkorder(db2, "o1"); p2.run_order("o1")
    mkorder(db2, "o2", "change", product_id="prod-o1", brief="holiday policy"); p2.run_order("o2")
    assert w2.live[0][4] == {"health": "https://h.example/healthz"}


def test_world_client_report_change_live_arguments():
    calls = []

    def handler(req):
        body = json.loads(req.content or b"{}")
        if body.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}})
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        calls.append(body["params"]["arguments"])
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"structuredContent": {"ok": True, "data": {}}}})

    w = McpWorld("https://w/mcp", "ft", client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
    w.report_change_live("o2", "p", "2.0.0", "abc1234")
    w.report_change_live("o2", "p", "2.0.0", "abc1234", {"health": "https://h.example/healthz", "bad": "http://x"})
    assert calls[0] == {"order_id": "o2", "version": "2.0.0", "commit_sha": "abc1234"}
    assert calls[1] == {"order_id": "o2", "version": "2.0.0", "commit_sha": "abc1234", "endpoints": {"health": "https://h.example/healthz"}}


def test_local_app_starts_without_relay_configuration():
    app = create_app(CFG, Db(), pipeline=None)
    with TestClient(app) as c:
        raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "describe", "arguments": {}}}).encode()
        d = c.post("/mcp", content=raw, headers=headers(S, raw)).json()["result"]["structuredContent"]
        assert d["contract_version"] == "1"


def test_incomplete_relay_config_does_not_crash_local_dev():
    from dataclasses import replace
    app = create_app(replace(CFG, relay_url="https://example.invalid/relay"), Db(), pipeline=None)
    with TestClient(app) as c:
        assert c.get("/healthz").json() == {"status": "ok"}
        assert getattr(app.state, "relay", None) is None
