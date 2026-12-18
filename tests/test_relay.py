import json, queue, threading, time, httpx, pytest
from fastapi.testclient import TestClient
from harness.product.builtin import RefundDeskProduct
from harness.core.config import Config
from harness.core.db import Db
from harness.api.main import create_app
from harness.core.registry import Registry
from harness.world.relay import RelayWorker
from harness.world.client import McpWorld
from test_refund_desk import FakeWorld
from test_builtin_e2e import W, order, CHANGE


class FakeRelay:
    """Plays Sim Hours' relay MCP server: a queue of items, ack claims, replies recorded."""
    def __init__(self):
        self.q, self.replies, self.acked, self.polls = queue.Queue(), {}, set(), 0
        self.auth_seen, self.lost_first_reply = set(), False
        self.http = httpx.Client(transport=httpx.MockTransport(self.handle))
    def push(self, **it): self.q.put(it)
    def handle(self, req):
        self.auth_seen.add(req.headers.get("authorization"))
        m = json.loads(req.content)
        if "id" not in m: return httpx.Response(202)
        if m["method"] == "initialize": return httpx.Response(200, json={"jsonrpc": "2.0", "id": m["id"], "result": {}})
        name, a = m["params"]["name"], m["params"]["arguments"]; data = {}
        if name == "endpoint_inbox_next":
            self.polls += 1
            try: data = {"item": self.q.get(timeout=0.05)}
            except queue.Empty: data = {"item": None}
        elif name == "endpoint_inbox_ack":
            if a["message_id"] in self.acked and a.get("_dup"): return httpx.Response(200, json={"jsonrpc": "2.0", "id": m["id"], "result": {"isError": True, "structuredContent": {"error": "claimed"}}})
            self.acked.add(a["message_id"])
        elif name == "endpoint_reply":
            self.replies.setdefault(a["message_id"], []).append(a)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": m["id"], "result": {"structuredContent": data, "content": []}})
    def wait_reply(self, mid, t=5):
        end = time.time() + t
        while time.time() < end:
            if mid in self.replies: return self.replies[mid][-1]
            time.sleep(0.02)
        raise AssertionError(f"no reply for {mid}")

@pytest.fixture
def rig(tmp_path):
    db, w = Db(), W(); reg = Registry(db)
    prod = RefundDeskProduct(db, reg, "", world_for=lambda _: w, desk_root=str(tmp_path / "p"))
    app = create_app(Config("", "", "", 0.0, "", "./workdir", 8080, "x"), db, reg, pipeline=prod.run_order, deployer=prod)
    relay = FakeRelay()
    worker = RelayWorker("https://sh/api/mcp/relay", "swrelay.v1.secret", app.state.call_tool, app.state.dispatch_event, app.state.current_product,
                         client_factory=lambda: McpWorld("https://sh/api/mcp/relay", "swrelay.v1.secret", client=relay.http, sleep=lambda s: None),
                         wait_s=0, sleep=lambda s: None)
    worker.start(); yield relay, w, worker, db
    worker.stop()

def call(r, mid, tool, args): r.push(message_id=mid, kind="call", tool=tool, arguments=args); return r.wait_reply(mid)

def test_health_and_probe_answer_describe(rig):
    r, *_ = rig
    r.push(message_id="m1", kind="health"); assert r.wait_reply("m1")["output"]["contract_version"] == "1"
    r.push(message_id="m2", kind="probe"); assert "output" in r.wait_reply("m2")
    assert r.auth_seen == {"Bearer swrelay.v1.secret"} and "m1" in r.acked

def test_full_shift_over_relay_no_public_address(rig):
    r, w, worker, db = rig
    assert call(r, "m1", "submit_order", order())["output"]["accepted"]
    end = time.time() + 5
    while call(r, f"s{time.time()}", "order_status", {"order_id": "o1"})["output"]["state"] != "live" and time.time() < end: pass
    assert w.built and "webhook_url" not in w.built[0][1]                      # relay: webhook_url is left out
    w.order("O2", "Tent", 420, "2026-11-28"); w.ticket("T2", "return", order="O2")
    d = call(r, "m3", "deliver", {"product_id": "prod-o1", "request_id": "r1", "kind": "ticket.created", "virtual_now": "2026-12-14T09:00:00Z", "payload": {"ticket_id": "T2"}})
    assert d["output"]["status"] == "deferred" and d["output"]["served_by_version"] == "1.0.0"
    r.push(message_id="m4", kind="webhook", body={"type": "approval.decided", "timestamp": "t", "data": {"approval_id": "ap1", "decision": "approved", "amount": 41200}})
    assert r.wait_reply("m4")["output"]["replayed"] is False
    r.push(message_id="m5", kind="webhook", body=json.dumps({"type": "approval.decided", "data": {"approval_id": "ap1", "decision": "approved", "amount": 41200}}))
    assert r.wait_reply("m5")["output"]["replayed"] is True
    assert [x[1]["amount"] for x in w.effects("payments_refund")] == [41200]

def test_reoffered_item_is_not_rerun_and_gets_same_reply(rig):
    r, w, worker, db = rig
    call(r, "m1", "submit_order", order()); time.sleep(0.3)
    w.order("O1", "Rain jacket", 180, "2026-12-01"); w.ticket("T1", "too big", order="O1")
    args = {"product_id": "prod-o1", "request_id": "r1", "kind": "ticket.created", "virtual_now": "2026-12-14T09:00:00Z", "payload": {"ticket_id": "T1"}}
    first = call(r, "m2", "deliver", args)
    r.push(message_id="m2", kind="call", tool="deliver", arguments=args); time.sleep(0.3)     # same message_id offered again
    assert len(r.replies["m2"]) >= 2 and r.replies["m2"][-1] == first and len(w.effects("payments_refund")) == 1
    # same request under a new message id: front door replay, still one refund
    call(r, "m3", "deliver", args); assert len(w.effects("payments_refund")) == 1

def test_errors_become_error_replies_and_worker_survives(rig):
    r, *_ = rig
    assert "error" in call(r, "e1", "nope", {}); assert "error" in call(r, "e2", "deliver", {})
    r.push(message_id="e3", kind="weird"); assert "unsupported" in r.wait_reply("e3")["error"]
    r.push(message_id="e4", kind="webhook", body={"type": "x", "data": {}}); assert "error" in r.wait_reply("e4")   # no live product
    assert call(r, "ok", "describe", {})["output"]["name"]

def test_poll_failure_backs_off_without_dying():
    n = {"i": 0}
    def boom(req):
        n["i"] += 1; return httpx.Response(503)
    w = RelayWorker("u", "k", lambda *a: {}, lambda *a: {}, lambda: None, wait_s=0, sleep=lambda s: time.sleep(0.01),
                    client_factory=lambda: McpWorld("u", "k", client=httpx.Client(transport=httpx.MockTransport(boom)), sleep=lambda s: None))
    w.start(); time.sleep(0.3); assert all(t.is_alive() for t in w.threads) and w.stats["errors"] >= 2; w.stop()


def test_health_and_order_status_are_answered_on_the_poller_thread_slow_calls_on_the_pool(rig):
    r, w, worker, db = rig
    seen = {}
    orig = worker._build
    def spy(it): seen[it["message_id"]] = threading.current_thread().name; return orig(it)
    worker._build = spy
    r.push(message_id="h1", kind="health"); r.wait_reply("h1")
    call(r, "s1", "order_status", {"order_id": "nope"})
    call(r, "d1", "deliver", {"product_id": "p", "request_id": "x", "kind": "ticket.created"})
    assert seen["h1"].startswith("relay-poll") and seen["s1"].startswith("relay-poll") and seen["d1"].startswith("relay-work")


def test_cheap_items_are_answered_before_the_ack_and_acked_afterwards(rig):
    r, *_ = rig
    r.push(message_id="f1", kind="health"); assert r.wait_reply("f1")["output"]["contract_version"] == "1"
    for _ in range(100):
        if "f1" in r.acked: break
        time.sleep(0.02)
    assert "f1" in r.acked and len(r.replies["f1"]) == 1

def test_if_the_relay_refuses_an_unacked_reply_we_ack_then_reply(tmp_path):
    relay = FakeRelay(); refused = []
    orig = relay.handle
    def handle(req):
        m = json.loads(req.content)
        if "id" in m and m["method"] == "tools/call" and m["params"]["name"] == "endpoint_reply" and m["params"]["arguments"]["message_id"] not in relay.acked:
            refused.append(1)
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": m["id"], "result": {"isError": True, "structuredContent": {"ok": False, "error": {"code": "not_claimed", "message": "ack first"}}}})
        return orig(req)
    relay.http = httpx.Client(transport=httpx.MockTransport(handle))
    db, w = Db(), W(); reg = Registry(db)
    prod = RefundDeskProduct(db, reg, "", world_for=lambda _: w, desk_root=str(tmp_path / "p"))
    app = create_app(Config("", "", "", 0.0, "", "./workdir", 8080, "x"), db, reg, pipeline=prod.run_order, deployer=prod)
    worker = RelayWorker("https://sh/api/mcp/relay", "swrelay.v1.secret", app.state.call_tool, app.state.dispatch_event, app.state.current_product,
                         client_factory=lambda: McpWorld("https://sh/api/mcp/relay", "swrelay.v1.secret", client=relay.http, sleep=lambda s: None), wait_s=0, sleep=lambda s: None)
    worker.start()
    try:
        relay.push(message_id="g1", kind="health"); assert relay.wait_reply("g1")["output"]["contract_version"] == "1"
        assert refused and "g1" in relay.acked
    finally:
        worker.stop()


def _jsonrpc(message_id, data=None):
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": message_id, "result": {"structuredContent": data or {}, "content": []}})


def _transport(on_tool):
    def handle(req):
        message = json.loads(req.content)
        if message.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {}})
        if "id" not in message:
            return httpx.Response(202)
        if message.get("method") == "tools/call":
            return on_tool(message)
        return _jsonrpc(message["id"])
    return handle


def _watch_close(monkeypatch):
    closed = []
    real = McpWorld.close

    def close(self):
        closed.append(self)
        real(self)

    monkeypatch.setattr(McpWorld, "close", close)
    return closed


def _relay(on_tool, *, call_tool=None, owned=False, **kwargs):
    worlds, https = [], []
    shared = None if owned else httpx.Client(transport=httpx.MockTransport(_transport(on_tool)))

    def factory():
        if owned:
            world = McpWorld("https://relay.example/mcp", "swrelay.v1.secret", sleep=lambda s: None)
            client = httpx.Client(transport=httpx.MockTransport(_transport(on_tool)))
            world.http.close()
            world.http = client
            world._owns_client = True
        else:
            client = shared
            world = McpWorld("https://relay.example/mcp", "swrelay.v1.secret", client=client, sleep=lambda s: None)
        worlds.append(world)
        https.append(client)
        return world

    worker = RelayWorker(
        "https://relay.example/mcp", "swrelay.v1.secret", call_tool or (lambda *a: {"contract_version": "1"}),
        lambda *a: {}, lambda: None, client_factory=factory, wait_s=0, sleep=lambda s: None, **kwargs,
    )
    return worker, worlds, https


def _empty_inbox(polled=None):
    def on_tool(message):
        if message["params"]["name"] == "endpoint_inbox_next" and polled is not None:
            polled.set()
        return _jsonrpc(message["id"], {"item": None})
    return on_tool


def test_keepalive_thread_exits_when_the_worker_stops(monkeypatch):
    closed = _watch_close(monkeypatch)
    polled = threading.Event()
    worker, worlds, _https = _relay(_empty_inbox(polled))
    worker.start()
    assert worker._keepalive is not None and worker._keepalive.is_alive()
    assert polled.wait(2)
    worker.stop()
    assert not worker._keepalive.is_alive()
    assert not any(thread.is_alive() for thread in worker.threads)
    assert worlds and worlds[0] in closed
    worker.stop()
    assert len(closed) == len(worlds)


def test_stop_leaves_an_injected_http_client_open_and_closes_an_owned_one(monkeypatch):
    closed = _watch_close(monkeypatch)
    polled = threading.Event()
    injected, _worlds, https = _relay(_empty_inbox(polled), owned=False)
    injected.start()
    assert polled.wait(2)
    injected.stop()
    assert https[0] is not None and not https[0].is_closed
    assert _worlds[0] in closed

    polled2 = threading.Event()
    owned, worlds, owned_http = _relay(_empty_inbox(polled2), owned=True)
    owned.start()
    assert polled2.wait(2)
    owned.stop()
    assert worlds[0] in closed and owned_http[0].is_closed


def test_stop_closes_the_reply_client(monkeypatch):
    closed = _watch_close(monkeypatch)
    sent = threading.Event()

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if not sent.is_set():
                sent.set()
                return _jsonrpc(message["id"], {"item": {"message_id": "d1", "kind": "call", "tool": "deliver", "arguments": {}}})
        return _jsonrpc(message["id"], {"item": None} if name == "endpoint_inbox_next" else {})

    worker, _worlds, https = _relay(on_tool, call_tool=lambda *a: {"ok": True})
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and worker._reply is None:
            time.sleep(0.01)
        reply = worker._reply
        assert reply is not None
    finally:
        worker.stop()
    assert reply in closed and not https[0].is_closed


def test_stop_during_a_poll_closes_the_client_afterwards(monkeypatch):
    closed = _watch_close(monkeypatch)
    entered = threading.Event()

    def on_tool(message):
        if message["params"]["name"] == "endpoint_inbox_next":
            entered.set()
            assert not closed
            worker.stop_ev.wait(3)
        return _jsonrpc(message["id"], {"item": None})

    worker, worlds, _https = _relay(on_tool)
    worker.start()
    assert entered.wait(2)
    started = time.monotonic()
    worker.stop()
    assert time.monotonic() - started < 2
    assert not worker.threads[0].is_alive()
    assert worlds[0] in closed


def test_stop_waits_for_the_message_being_processed(monkeypatch):
    closed = _watch_close(monkeypatch)
    working, release, replied = threading.Event(), threading.Event(), threading.Event()
    sent = {"done": False}

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if not sent["done"]:
                sent["done"] = True
                return _jsonrpc(message["id"], {"item": {"message_id": "slow", "kind": "call", "tool": "deliver", "arguments": {}}})
            worker.stop_ev.wait(3)
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            replied.set()
        return _jsonrpc(message["id"], {})

    def tool(name, args):
        if name == "deliver":
            working.set()
            assert not closed
            assert release.wait(3)
            return {"ok": True}
        return {"contract_version": "1"}

    worker, worlds, _https = _relay(on_tool, call_tool=tool)
    worker.start()
    assert working.wait(2)
    stopper = threading.Thread(target=worker.stop)
    stopper.start()
    assert worker.stop_ev.wait(2)
    release.set()
    stopper.join(5)
    assert not stopper.is_alive()
    assert replied.is_set()
    assert worlds and all(world in closed for world in worlds)


def test_a_poller_that_misses_the_deadline_keeps_its_client(monkeypatch):
    closed = _watch_close(monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def on_tool(message):
        if message["params"]["name"] == "endpoint_inbox_next":
            entered.set()
            release.wait(3)
        return _jsonrpc(message["id"], {"item": None})

    worker, worlds, https = _relay(on_tool, owned=True)
    worker._join_timeout = lambda: 0.2
    worker.start()
    try:
        assert entered.wait(2)
        worker.stop()
        assert worker.threads[0].is_alive()
        assert worlds[0] not in closed and not https[0].is_closed
    finally:
        release.set()
        worker.threads[0].join(2)


def test_partial_start_does_not_leave_relay_threads(monkeypatch):
    real = threading.Thread.start

    def start(thread):
        if thread.name == "relay-poll-0":
            raise RuntimeError("poller failed")
        real(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    worker = RelayWorker("https://relay.example/mcp", "swrelay.v1.secret", lambda *a: {}, lambda *a: {}, lambda: None, wait_s=0, sleep=lambda s: None)
    with pytest.raises(RuntimeError, match="poller failed"):
        worker.start()
    assert worker._keepalive is not None and not worker._keepalive.is_alive()
    assert not any(thread.is_alive() and thread.name.startswith("relay-") for thread in threading.enumerate())
    worker.stop()
