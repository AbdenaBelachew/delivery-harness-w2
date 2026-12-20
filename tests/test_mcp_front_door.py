import base64, json, time, httpx, pytest
from fastapi.testclient import TestClient
from harness.core.config import Config
from harness.core.db import Db
from harness.api.main import create_app
from harness.world.client import McpWorld, WorldError, world_factory
from harness.core.auth import sign
from sw import headers

S = "whsec_" + base64.b64encode(b"k" * 16).decode()
CFG = Config("", "", "", 0.0, "", "./workdir", 8080, S)


def rpc(c, method, params=None, id=1, secret=S, ts=None):
    raw = json.dumps({"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}).encode()
    return c.post("/mcp", content=raw, headers=headers(secret, raw, ts))

def call(c, name, args=None, **k):
    r = rpc(c, "tools/call", {"name": name, "arguments": args or {}}, **k)
    assert r.status_code == 200, r.text
    return r.json()["result"]

@pytest.fixture
def env():
    runs = []
    app = create_app(CFG, Db(), pipeline=lambda oid: runs.append(oid))
    return TestClient(app), app.state.registry, runs

WORLD = {"mcp_url": "https://w/mcp", "factory_token": "ft", "app_token": "at", "webhook_secret": S, "inbound_url": "u", "inbound_secret": "s", "expires_at": "x"}
ORDER = {"order_id": "o1", "run_id": "r1", "kind": "new_product", "client_name": "Halden", "request_text": "refunds", "world": WORLD, "virtual_now": "2026-12-01T00:00:00Z"}

def test_signature_enforced(env):
    c = env[0]
    assert c.post("/mcp", content=b"{}").status_code == 401
    assert rpc(c, "tools/list", secret="whsec_" + base64.b64encode(b"z" * 16).decode()).status_code == 401
    assert rpc(c, "tools/list", ts=1).status_code == 401

def test_initialize_list_and_notification(env):
    c = env[0]
    r = rpc(c, "initialize", {"protocolVersion": "2025-03-26"}).json()["result"]
    assert r["serverInfo"]["name"] and "tools" in r["capabilities"]
    names = [t["name"] for t in rpc(c, "tools/list").json()["result"]["tools"]]
    assert names == ["describe", "submit_order", "order_status", "deliver"]
    raw = b'{"jsonrpc":"2.0","method":"notifications/initialized"}'
    assert c.post("/mcp", content=raw, headers=headers(S, raw)).status_code == 202
    assert c.get("/mcp").status_code == 405

def test_describe(env):
    d = call(env[0], "describe")["structuredContent"]
    assert d["contract_version"] == "1" and d["name"] and d["version"]

def test_submit_order_accepts_once_and_runs_pipeline_once(env):
    c, _, runs = env
    a = call(c, "submit_order", ORDER)["structuredContent"]
    b = call(c, "submit_order", ORDER)["structuredContent"]
    assert a == b and a["accepted"] and a["product_id"] == "prod-o1"   # repeat gives the identical answer
    assert runs == ["o1"]
    assert call(c, "order_status", {"order_id": "o1"})["structuredContent"]["state"] == "queued"

def test_submit_order_schema_lists_factory_required_fields(env):
    tools = {t["name"]: t for t in rpc(env[0], "tools/list").json()["result"]["tools"]}
    schema = tools["submit_order"]["inputSchema"]
    assert schema["required"] == ["order_id", "run_id", "kind", "client_name", "request_text", "world", "virtual_now"]
    assert schema["properties"]["world"]["required"] == ["mcp_url", "factory_token", "app_token", "expires_at"]
    for field in ("webhook_secret", "inbound_url", "inbound_secret"):
        assert field in schema["properties"]["world"]["properties"]
    assert "model_gateway" in schema["properties"] and "model_gateway" not in schema["required"]


def test_submit_validation_and_unknown_order_are_tool_errors(env):
    c = env[0]
    assert call(c, "submit_order", {"order_id": "x", "kind": "bogus"})["isError"]
    assert call(c, "submit_order", {**ORDER, "kind": "change"})["isError"]
    assert call(c, "order_status", {"order_id": "nope"})["isError"]
    assert rpc(c, "tools/call", {"name": "nope"}).json()["error"]["code"] == -32602
    assert rpc(c, "bogus").json()["error"]["code"] == -32601

def test_deliver_contract_shape_version_and_idempotency(env):
    c, reg, _ = env; seen = []
    reg.register("p", "v2", lambda pl: seen.append(pl) or {"status": "handled", "body": {"ok": 1}}); reg.activate("p", "v2")
    args = {"product_id": "p", "request_id": "r1", "kind": "ticket.created", "virtual_now": "2026-12-14T09:00:00Z", "payload": {"t": 1}}
    a = call(c, "deliver", args)["structuredContent"]; b = call(c, "deliver", args)["structuredContent"]
    assert a == b == {"request_id": "r1", "status": "handled", "served_by_version": "2.0.0", "summary": '{"ok": 1}'}
    assert len(seen) == 1 and seen[0]["kind"] == "ticket.created" and seen[0]["virtual_now"].startswith("2026-12-14") and seen[0]["request_id"] == "r1"

def test_deliver_no_version_rejected_and_summary_capped(env):
    c, reg, _ = env
    assert call(c, "deliver", {"product_id": "p", "request_id": "a", "kind": "k"})["structuredContent"]["status"] == "rejected"
    reg.register("q", "v1", lambda pl: {"status": "handled", "body": {"x": "y" * 5000}}); reg.activate("q", "v1")
    assert len(call(c, "deliver", {"product_id": "q", "request_id": "b", "kind": "k"})["structuredContent"]["summary"]) == 2000

def wh(c, pid, body, wid, secret=S):
    raw = json.dumps(body).encode()
    return c.post(f"/webhooks/{pid}", content=raw, headers=headers(secret, raw, wid=wid))

def test_webhook_verified_deduped_by_event_and_id(env):
    c, reg, _ = env; seen = []
    call(c, "submit_order", ORDER)
    reg.register("prod-o1", "v1", lambda pl: seen.append(pl) or {"status": "handled"}); reg.activate("prod-o1", "v1")
    ev = {"type": "approval.decided", "timestamp": "t", "data": {"approval_id": "ap1", "decision": "approved", "amount": 412}}
    assert wh(c, "prod-o1", ev, "m1").json()["replayed"] is False
    assert wh(c, "prod-o1", ev, "m1").json()["replayed"] is True       # retry, same id
    assert wh(c, "prod-o1", ev, "m2").json()["replayed"] is True       # duplicate event, new id
    assert len(seen) == 1 and seen[0]["kind"] == "webhook" and seen[0]["type"] == "approval.decided"
    ev2 = {**ev, "data": {**ev["data"], "decision": "rejected"}}
    assert wh(c, "prod-o1", ev2, "m3").json()["replayed"] is False and len(seen) == 2
    other = "whsec_" + base64.b64encode(b"o" * 16).decode()
    assert wh(c, "prod-o1", ev, "m9", secret=other).status_code == 401
    assert wh(c, "unknown", ev, "m9").status_code == 401

# ---------- world client against a fake MCP server ----------
def fake_world(calls, fail_first=0, sse=False):
    state = {"n": 0}
    def handler(req: httpx.Request):
        assert req.headers["authorization"] == "Bearer ft"
        m = json.loads(req.content)
        if "id" not in m:
            return httpx.Response(202)
        calls.append(m["method"] if m["method"] != "tools/call" else (m["params"]["name"], m["params"]["arguments"]))
        if m["method"] == "tools/call" and state["n"] < fail_first:
            state["n"] += 1; return httpx.Response(503)
        if m["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": m["id"], "result": {}}, headers={"mcp-session-id": "s1"})
        assert req.headers.get("mcp-session-id") == "s1"
        name = m["params"]["name"]
        data = {"view": {"client": "Halden", "brief": "Refund desk", "people": [{"id": "rosa", "name": "Rosa", "role": "head of ops"}]},
                "ask_person": {"reply": "70%"}, "mark_build_complete": {"seq": 1}, "report_change_live": {"seq": 2}}[name]
        body = {"jsonrpc": "2.0", "id": m["id"], "result": {"structuredContent": data, "content": []}}
        if sse:
            return httpx.Response(200, text=f"event: message\ndata: {json.dumps(body)}\n\n", headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=body)
    return httpx.Client(transport=httpx.MockTransport(handler))

@pytest.mark.parametrize("sse", [False, True])
def test_world_client(sse):
    calls = []; w = McpWorld("https://w/mcp", "ft", client=fake_world(calls, sse=sse), sleep=lambda s: None)
    b = w.brief("o1")
    assert b["people"] == [{"id": "rosa", "name": "Rosa", "role": "head of ops", "hints": [], "suggested": []}] and b["summary"] == "Refund desk"
    assert w.ask("o1", "rosa", "q" * 900) == "70%"
    w.mark_build_complete("o1", {"version": "1.0.0"}); w.report_change_live("o2", "p", "2.0.0", "abc")
    w.report_change_live("o2", "p", "2.0.0", "abc", {"health": "https://h.example/healthz"})
    assert calls[0] == "initialize" and calls.count("initialize") == 1
    assert ("ask_person", {"persona_id": "rosa", "question": "q" * 500}) in calls
    assert ("report_change_live", {"order_id": "o2", "version": "2.0.0", "commit_sha": "abc"}) in calls
    assert ("report_change_live", {"order_id": "o2", "version": "2.0.0", "commit_sha": "abc", "endpoints": {"health": "https://h.example/healthz"}}) in calls

def test_world_retries_503_then_fails_clearly():
    calls = []; w = McpWorld("https://w/mcp", "ft", client=fake_world(calls, fail_first=2), sleep=lambda s: None)
    assert w.view()["client"] == "Halden"
    w2 = McpWorld("https://w/mcp", "ft", client=fake_world([], fail_first=99), sleep=lambda s: None)
    with pytest.raises(WorldError) as e: w2.view()
    assert "ft" not in str(e.value)

def test_world_factory_uses_order_credentials():
    w = world_factory(fake_world([]))({"world": WORLD}); assert w.url == "https://w/mcp"
