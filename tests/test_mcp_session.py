"""Relay session behaviour. Every HTTP call is a mock. No network and no relay key."""
import json
import threading
import time

import httpx
import pytest

from harness.world.client import McpWorld, WorldError
from harness.world.relay import MAX_CONCURRENT_POLLS, POLLERS, RelayWorker


def _rpc(req):
    return json.loads(req.content)


def _ok(rid, result=None, status=200, headers=None):
    body = {"jsonrpc": "2.0", "id": rid, "result": {} if result is None else result}
    return httpx.Response(status, json=body, headers=headers or {})


class Script:
    def __init__(self, on_call):
        self.on_call = on_call
        self.seen = []
        self.init = {"n": 0, "max": 0}
        self._lock = threading.Lock()

    def __call__(self, req):
        message = _rpc(req)
        self.seen.append((message.get("method"), req.headers.get("mcp-session-id"), message.get("id")))
        if message.get("method") == "initialize":
            with self._lock:
                self.init["n"] += 1
                self.init["max"] = max(self.init["max"], self.init["n"])
            try:
                return self.on_call(req, message, True)
            finally:
                with self._lock:
                    self.init["n"] -= 1
        if "id" not in message:
            return httpx.Response(202)
        return self.on_call(req, message, False)


def world(handler, **kw):
    return McpWorld("https://relay.example/mcp", "swrelay.v1.secret", client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None, **kw)


def test_concurrent_callers_share_one_initialize():
    gate = Script(lambda req, message, is_init: (_slow(), _ok(message["id"], headers={"mcp-session-id": "shared"}))[1] if is_init else _ok(message["id"], {"tools": []}))

    def _slow():
        time.sleep(0.05)

    clients = [world(gate) for _ in range(6)]
    threads = [threading.Thread(target=c.list_tools) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join(2)
    assert gate.init["max"] == 1
    assert all(not t.is_alive() for t in threads)


def test_missing_session_id_is_not_an_error():
    def on_call(req, message, is_init):
        return _ok(message["id"], {"tools": []})

    gate = Script(on_call)
    assert world(gate).list_tools() == []
    methods = [m for m, _sid, _i in gate.seen]
    assert methods[0] == "initialize"
    assert all(sid is None for _m, sid, _i in gate.seen)


def test_http_202_notification_is_accepted():
    notes = []

    def handler(req):
        message = _rpc(req)
        if "id" not in message:
            notes.append(message["method"])
            return httpx.Response(202)
        return _ok(message["id"], {"tools": []})

    world(handler).list_tools()
    assert notes == ["notifications/initialized"]


def test_sse_keepalive_cannot_hold_a_call_past_the_read_deadline():
    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize":
            return _ok(message["id"])
        if "id" not in message:
            return httpx.Response(202)

        def body():
            for _ in range(20):
                time.sleep(0.05)
                yield b": keepalive\n"

        return httpx.Response(200, content=body(), headers={"content-type": "text/event-stream"})

    started = time.monotonic()
    with pytest.raises(WorldError) as exc:
        world(handler, read_timeout=0.3, retries=1).list_tools()
    assert exc.value.code == "ReadTimeout"
    assert time.monotonic() - started < 2


def test_sse_result_is_taken_without_waiting_for_the_stream_to_close():
    def handler(req):
        message = _rpc(req)
        if "id" not in message:
            return httpx.Response(202)
        payload = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": [{"name": "view"}]}})
        body = f"data: {payload}\n\n".encode()
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    assert world(handler).list_tools() == [{"name": "view"}]


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failures_are_not_retried(status):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(status)

    with pytest.raises(WorldError) as exc:
        world(handler).list_tools()
    assert calls["n"] == 1 and exc.value.code == "auth" and "secret" not in str(exc.value)


def test_read_timeout_is_not_retried():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(WorldError) as exc:
        world(handler).list_tools()
    assert calls["n"] == 1 and exc.value.code == "ReadTimeout"


def test_connect_timeout_on_initialize_retries_then_fails():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        raise httpx.ConnectTimeout("down", request=req)

    with pytest.raises(WorldError) as exc:
        world(handler, retries=3).list_tools()
    assert calls["n"] == 3 and exc.value.code == "ConnectTimeout"


def test_expired_session_reinitializes_once():
    inits = {"n": 0}

    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize":
            inits["n"] += 1
            return _ok(message["id"], headers={"mcp-session-id": f"s{inits['n']}"})
        if "id" not in message:
            return httpx.Response(202)
        if req.headers.get("mcp-session-id") == "s1":
            return httpx.Response(404)
        return _ok(message["id"], {"tools": [{"name": "view"}]})

    assert world(handler).list_tools() == [{"name": "view"}]
    assert inits["n"] == 2


def test_failed_initialize_is_not_reused():
    state = {"fail": True}

    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize" and state["fail"]:
            raise httpx.ConnectTimeout("down", request=req)
        if "id" not in message:
            return httpx.Response(202)
        return _ok(message.get("id"), {"tools": []}, headers={"mcp-session-id": "fresh"})

    client = world(handler, retries=1)
    with pytest.raises(WorldError):
        client.list_tools()
    assert client._ready is False and client._session is None
    state["fail"] = False
    assert client.list_tools() == []
    assert client._session == "fresh"


def test_two_pollers_do_not_share_a_session_and_do_not_initialize_together():
    sessions = {"n": 0}
    inflight = {"n": 0, "max": 0}
    lock = threading.Lock()
    items = [{"message_id": "m1", "kind": "health"}, {"message_id": "m2", "kind": "health"}]

    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize":
            with lock:
                inflight["n"] += 1
                inflight["max"] = max(inflight["max"], inflight["n"])
                sessions["n"] += 1
                sid = f"s{sessions['n']}"
            time.sleep(0.05)
            with lock:
                inflight["n"] -= 1
            return _ok(message["id"], headers={"mcp-session-id": sid})
        if "id" not in message:
            return httpx.Response(202)
        name = message["params"]["name"]
        sent = req.headers.get("mcp-session-id")
        if name == "endpoint_inbox_next":
            with lock:
                item = items.pop(0) if items else None
            data = {"item": item}
        elif name == "endpoint_inbox_ack":
            assert sent in ("s1", "s2")
            data = {}
        else:
            data = {}
        return _ok(message["id"], {"structuredContent": data, "content": []})

    calls = []

    def tool(name, args):
        calls.append(name)
        return {"contract_version": "1", "name": "verified-delivery-harness"}

    worker = RelayWorker("https://relay.example/mcp", "swrelay.v1.secret", tool, lambda *a: {}, lambda: None,
                         client_factory=lambda: McpWorld("https://relay.example/mcp", "swrelay.v1.secret",
                                                         client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None),
                         wait_s=0, pollers=2, sleep=lambda s: None)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and calls.count("describe") < 2:
            time.sleep(0.02)
    finally:
        worker.stop()
    assert calls.count("describe") == 2
    assert inflight["max"] == 1
    assert POLLERS == 1 and MAX_CONCURRENT_POLLS == 4


def test_keepalive_does_not_open_sessions_while_the_poll_is_outstanding():
    started = threading.Event()
    release = threading.Event()
    inits = {"n": 0}

    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize":
            inits["n"] += 1
            return _ok(message["id"], headers={"mcp-session-id": "poll"})
        if "id" not in message:
            return httpx.Response(202)
        if message["params"]["name"] == "endpoint_inbox_next":
            started.set()
            release.wait(2)
            return _ok(message["id"], {"structuredContent": {"item": {"message_id": "h1", "kind": "health"}}, "content": []})
        return _ok(message["id"], {"structuredContent": {}, "content": []})

    worker = RelayWorker("https://relay.example/mcp", "swrelay.v1.secret", lambda *a: {"contract_version": "1"},
                         lambda *a: {}, lambda: None,
                         client_factory=lambda: McpWorld("https://relay.example/mcp", "swrelay.v1.secret",
                                                         client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None),
                         wait_s=0, pollers=1, sleep=lambda s: None)
    worker.KEEPALIVE_S = 0.05
    worker.start()
    try:
        assert started.wait(2)
        time.sleep(0.2)
        assert inits["n"] == 1 and worker._reply is None
        release.set()
        deadline = time.time() + 2
        while time.time() < deadline and worker.stats["replied"] < 1:
            time.sleep(0.02)
        assert worker.stats["replied"] >= 1
    finally:
        release.set()
        worker.stop()


def test_health_reply_stays_fast():
    once = {"done": False}

    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize":
            return _ok(message["id"])
        if "id" not in message:
            return httpx.Response(202)
        name = message["params"]["name"]
        if name == "endpoint_inbox_next" and not once["done"]:
            once["done"] = True
            data = {"item": {"message_id": "h1", "kind": "health"}}
        else:
            data = {"item": None} if name == "endpoint_inbox_next" else {}
        return _ok(message["id"], {"structuredContent": data, "content": []})

    worker = RelayWorker("https://relay.example/mcp", "swrelay.v1.secret", lambda *a: {"contract_version": "1", "name": "verified-delivery-harness"},
                         lambda *a: {}, lambda: None,
                         client_factory=lambda: McpWorld("https://relay.example/mcp", "swrelay.v1.secret",
                                                         client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None),
                         wait_s=0, sleep=lambda s: None)
    t0 = time.monotonic()
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and worker.stats["replied"] < 1:
            time.sleep(0.01)
        assert worker.stats["replied"] >= 1
        assert time.monotonic() - t0 < 1
    finally:
        worker.stop()
