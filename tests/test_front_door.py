import hashlib, hmac, json, time, threading
import pytest
from fastapi.testclient import TestClient
from harness.core.config import Config
from harness.core.db import Db
from harness.api.main import create_app

S = "sekret"
CFG = Config("", "", "", 0.0, "", "./workdir", 8080, S)

def post(c, path, body, secret=S, ts=None, bearer=None):
    raw = json.dumps(body).encode(); ts = ts or int(time.time())
    return c.post(path, content=raw, headers=__import__("sw").headers(secret, raw, ts))

@pytest.fixture
def env():
    app = create_app(CFG, Db(), pipeline=None)
    return TestClient(app), app.state.registry

def test_auth_failures(env):
    c, _ = env
    assert c.post("/describe", content=b"{}").status_code == 401
    assert post(c, "/describe", {}, secret="wrong").status_code == 401
    assert post(c, "/describe", {}, ts=1).status_code == 401
    assert post(c, "/describe", {}, secret="x").status_code == 401
    assert post(c, "/describe", {}).status_code == 200

def test_describe(env):
    assert post(env[0], "/describe", {}).json()["tools"] == ["describe", "submit_order", "order_status", "deliver"]

def test_submit_and_status_idempotent():
    calls = []
    app = create_app(CFG, Db(), pipeline=lambda oid: calls.append(oid)); c = TestClient(app)
    order = {"order_id": "o1", "run_id": "r1", "kind": "new_product", "client_name": "Halden", "request_text": "x",
             "virtual_now": "2026-12-01T00:00:00Z",
             "world": {"mcp_url": "https://w/mcp", "factory_token": "f", "app_token": "a", "expires_at": "2026-12-31T00:00:00Z"}}
    r1 = post(c, "/submit_order", order).json()
    r2 = post(c, "/submit_order", order).json()
    assert r1["state"] == "queued" and not r1["duplicate"] and r2["duplicate"]
    assert calls == ["o1"]
    assert post(c, "/order_status", {"order_id": "o1"}).json()["state"] == "queued"
    assert post(c, "/order_status", {"order_id": "nope"}).status_code == 404

def test_validation(env):
    c, _ = env
    assert post(c, "/submit_order", {}).status_code == 400
    assert post(c, "/submit_order", {"order_id": "o", "kind": "change"}).status_code == 400
    assert post(c, "/deliver", {"product_id": "p"}).status_code == 400

def test_deliver_no_version_rejected(env):
    r = post(env[0], "/deliver", {"product_id": "p", "request_id": "r1"}).json()
    assert r["status"] == "rejected"

def test_deliver_exactly_once_and_version_attribution(env):
    c, reg = env; n = []
    reg.register("p", "v1", lambda pl: n.append(1) or {"status": "handled", "body": {"n": len(n)}})
    assert reg.activate("p", "v1")
    a = post(c, "/deliver", {"product_id": "p", "request_id": "r1", "payload": {}}).json()
    b = post(c, "/deliver", {"product_id": "p", "request_id": "r1", "payload": {}}).json()
    assert a["status"] == "handled" and a["version"] == "v1" and not a["replayed"] and b["replayed"] and len(n) == 1
    row = c.app.state.db.conn.execute("SELECT serving_version,status FROM deliveries WHERE request_id='r1'").fetchone()
    assert row == ("v1", "handled")

def test_concurrent_duplicates_single_side_effect(env):
    c, reg = env; n = []
    reg.register("p", "v1", lambda pl: n.append(1) or {"status": "handled"}); reg.activate("p", "v1")
    out = []
    ts = [threading.Thread(target=lambda: out.append(post(c, "/deliver", {"product_id": "p", "request_id": "r"}).status_code)) for _ in range(10)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(n) == 1 and out == [200] * 10

def test_blue_green_switch_and_unhealthy_blocked_and_rollback(env):
    c, reg = env
    reg.register("p", "v1", lambda pl: {"status": "handled"}); reg.activate("p", "v1")
    reg.register("p", "v2", lambda pl: {"status": "handled"}, health=lambda: False)
    assert not reg.activate("p", "v2") and reg.active("p") == "v1"   # unhealthy: no switch
    assert post(c, "/deliver", {"product_id": "p", "request_id": "a"}).json()["version"] == "v1"
    reg.register("p", "v2", lambda pl: {"status": "handled"}); assert reg.activate("p", "v2")
    assert post(c, "/deliver", {"product_id": "p", "request_id": "b"}).json()["version"] == "v2"
    assert reg.rollback("p") and reg.active("p") == "v1"
    assert post(c, "/deliver", {"product_id": "p", "request_id": "c"}).json()["version"] == "v1"

def test_handler_error_deferred_not_retried(env):
    c, reg = env; n = []
    def bad(pl): n.append(1); raise RuntimeError("boom")
    reg.register("p", "v1", bad); reg.activate("p", "v1")
    r = post(c, "/deliver", {"product_id": "p", "request_id": "r"}).json()
    assert r["status"] == "deferred"
    post(c, "/deliver", {"product_id": "p", "request_id": "r"}); assert len(n) == 1

def test_invalid_handler_status_becomes_deferred(env):
    c, reg = env
    reg.register("p", "v1", lambda pl: {"status": "weird"}); reg.activate("p", "v1")
    assert post(c, "/deliver", {"product_id": "p", "request_id": "r"}).json()["status"] == "deferred"
