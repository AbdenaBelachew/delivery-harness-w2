"""Relay inbox protocol, durable processing, and restart recovery. Isolated DBs and fake relays only."""
import json
import threading
import time

import httpx
import pytest

from harness.core.db import Db
from harness.core.inbox import InboxStore
from harness.world.client import McpWorld
from harness.world.relay import RelayWorker, parse_inbox


def _jsonrpc(message_id, data=None, *, content=None, structured=True):
    result = {"content": content or []}
    if structured:
        result["structuredContent"] = data if data is not None else {}
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": message_id, "result": result})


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


def _worker(on_tool, *, inbox=None, call_tool=None, db=None):
    client = httpx.Client(transport=httpx.MockTransport(_transport(on_tool)))
    worker = RelayWorker(
        "https://relay.example/mcp", "swrelay.v1.secret",
        call_tool or (lambda name, args: {"ok": True, "tool": name, "order_id": (args or {}).get("order_id"), "run_id": (args or {}).get("run_id")}),
        lambda *a: {}, lambda: None,
        client_factory=lambda: McpWorld("https://relay.example/mcp", "swrelay.v1.secret", client=client, sleep=lambda s: None),
        wait_s=0, sleep=lambda s: None, inbox=inbox if inbox is not None else (InboxStore(db) if db is not None else None),
    )
    return worker


def test_parse_empty_single_multiple_nested_and_malformed():
    assert parse_inbox({"item": None})[0] == "empty"
    assert parse_inbox({})[0] == "empty"
    assert parse_inbox({"items": []})[0] == "empty"
    kind, items, _ = parse_inbox({"item": {"message_id": "m1", "kind": "call", "tool": "describe"}})
    assert kind == "messages" and items[0]["message_id"] == "m1"
    kind, items, _ = parse_inbox({"items": [{"message_id": "a"}, {"message_id": "b"}]})
    assert kind == "messages" and [i["message_id"] for i in items] == ["a", "b"]
    kind, items, _ = parse_inbox({"message_id": "top", "tool": "describe"})
    assert kind == "messages" and items[0]["message_id"] == "top"
    assert parse_inbox({"item": {"kind": "call"}})[0] == "malformed"
    assert parse_inbox({"unexpected": True})[0] == "malformed"
    assert parse_inbox({"error": {"code": "internal"}})[0] == "malformed"
    assert parse_inbox("nope")[0] == "malformed"
    assert parse_inbox(None)[0] == "malformed"


def test_structured_mcp_content_and_text_json_are_accepted():
    seen = []

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next" and not seen:
            seen.append("item")
            payload = {"item": {"message_id": "c1", "kind": "call", "tool": "describe", "arguments": {}}}
            return _jsonrpc(message["id"], payload, structured=False, content=[{"type": "text", "text": json.dumps(payload)}])
        if name == "endpoint_reply":
            seen.append(message["params"]["arguments"]["message_id"])
        return _jsonrpc(message["id"], {"item": None} if name == "endpoint_inbox_next" else {})

    worker = _worker(on_tool)
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and "c1" not in seen:
            time.sleep(0.02)
        assert "c1" in seen
    finally:
        worker.stop()


def test_malformed_inbox_is_not_treated_as_empty_and_poller_survives():
    polls = {"n": 0}

    def on_tool(message):
        if message["params"]["name"] == "endpoint_inbox_next":
            polls["n"] += 1
            return _jsonrpc(message["id"], {"mystery": 1})
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool)
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and worker.stats.get("malformed", 0) < 1:
            time.sleep(0.02)
        assert worker.stats["malformed"] >= 1
        assert all(t.is_alive() for t in worker.threads)
        assert worker.health()["poller_alive"] is True
    finally:
        worker.stop()


def test_mcp_error_and_invalid_json_do_not_kill_the_poller():
    n = {"i": 0}

    def handle(req):
        n["i"] += 1
        if n["i"] < 3:
            return httpx.Response(200, content=b"not-json")
        message = json.loads(req.content)
        if message.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {}})
        if "id" not in message:
            return httpx.Response(202)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32000, "message": "boom"}})

    worker = RelayWorker(
        "https://relay.example/mcp", "k", lambda *a: {}, lambda *a: {}, lambda: None, wait_s=0, sleep=lambda s: time.sleep(0.01),
        client_factory=lambda: McpWorld("https://relay.example/mcp", "k", client=httpx.Client(transport=httpx.MockTransport(handle)), sleep=lambda s: None),
    )
    worker.start()
    try:
        time.sleep(0.3)
        assert all(t.is_alive() for t in worker.threads)
        assert worker.stats["errors"] >= 1
    finally:
        worker.stop()


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_http_retry_status_keeps_poller_alive(status):
    n = {"i": 0}

    def handle(req):
        n["i"] += 1
        if n["i"] < 4:
            return httpx.Response(status)
        message = json.loads(req.content)
        if message.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {}})
        if "id" not in message:
            return httpx.Response(202)
        return _jsonrpc(message["id"], {"item": None})

    worker = RelayWorker(
        "https://relay.example/mcp", "k", lambda *a: {}, lambda *a: {}, lambda: None, wait_s=0, sleep=lambda s: time.sleep(0.01),
        client_factory=lambda: McpWorld("https://relay.example/mcp", "k", retries=4, client=httpx.Client(transport=httpx.MockTransport(handle)), sleep=lambda s: None),
    )
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and worker.stats.get("empty", 0) < 1:
            time.sleep(0.02)
        assert all(t.is_alive() for t in worker.threads)
        assert worker.stats.get("empty", 0) >= 1
    finally:
        worker.stop()


def test_reply_is_not_marked_sent_until_endpoint_reply_succeeds(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    replies = {"n": 0}
    delivered = threading.Event()

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if replies["n"] == 0 and not delivered.is_set():
                return _jsonrpc(message["id"], {"item": {"message_id": "r1", "kind": "call", "tool": "deliver", "arguments": {"request_id": "x"}}})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            replies["n"] += 1
            if replies["n"] < 3:
                return httpx.Response(503)
            delivered.set()
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool, inbox=inbox)
    worker.start()
    try:
        assert delivered.wait(3)
        row = inbox.get("r1")
        assert row["state"] == "replied"
        assert "r1" in worker.replied
    finally:
        worker.stop()


def test_retry_exhaustion_leaves_reply_pending_and_does_not_rerun(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    runs = {"n": 0}

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if inbox.get("p1") is None:
                return _jsonrpc(message["id"], {"item": {"message_id": "p1", "kind": "call", "tool": "deliver", "arguments": {}}})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            return httpx.Response(503)
        return _jsonrpc(message["id"], {})

    def tool(name, args):
        runs["n"] += 1
        return {"ok": True}

    worker = _worker(on_tool, inbox=inbox, call_tool=tool)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and (inbox.get("p1") or {}).get("state") != "reply_pending":
            time.sleep(0.02)
        row = inbox.get("p1")
        assert row["state"] == "reply_pending"
        assert "p1" not in worker.replied
        assert runs["n"] == 1
    finally:
        worker.stop()


def test_duplicate_message_does_not_create_or_rerun(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    runs = {"n": 0}
    offered = {"n": 0}

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            offered["n"] += 1
            if offered["n"] <= 2:
                return _jsonrpc(message["id"], {"item": {"message_id": "d1", "kind": "call", "tool": "submit_order",
                                                        "arguments": {"order_id": "larkspur-order-1", "run_id": "01a28e97-686b-742b-8d9f-a7e2bc42fda7",
                                                                      "product_id": "prod-larkspur-order-1"}}})
            return _jsonrpc(message["id"], {"item": None})
        return _jsonrpc(message["id"], {})

    def tool(name, args):
        runs["n"] += 1
        return {"accepted": True, "order_id": args.get("order_id"), "run_id": args.get("run_id")}

    worker = _worker(on_tool, inbox=inbox, call_tool=tool)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and (inbox.get("d1") or {}).get("state") != "replied":
            time.sleep(0.02)
        time.sleep(0.2)
        assert runs["n"] == 1
        assert inbox.get("d1")["state"] == "replied"
    finally:
        worker.stop()


def test_restart_recovers_reply_pending_without_rerunning(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    item = {"message_id": "rec1", "kind": "call", "tool": "deliver", "arguments": {"request_id": "z"}}
    inbox.persist(item)
    inbox.set_state("rec1", "reply_pending", reply={"message_id": "rec1", "output": {"status": "handled"}})
    sent = []
    runs = {"n": 0}

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            sent.append(message["params"]["arguments"])
        return _jsonrpc(message["id"], {})

    def tool(name, args):
        runs["n"] += 1
        return {"status": "handled"}

    worker = _worker(on_tool, inbox=inbox, call_tool=tool)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and not sent:
            time.sleep(0.02)
        assert sent and sent[0]["message_id"] == "rec1"
        assert runs["n"] == 0
        assert inbox.get("rec1")["state"] == "replied"
    finally:
        worker.stop()


def test_restart_resumes_processing_interrupted_message(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    item = {"message_id": "proc1", "kind": "call", "tool": "submit_order",
            "arguments": {"order_id": "larkspur-order-1", "run_id": "run-live", "product_id": "prod-larkspur-order-1"}}
    inbox.persist(item)
    inbox.set_state("proc1", "processing")
    seen = []

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            seen.append(message["params"]["arguments"])
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool, inbox=inbox)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and not seen:
            time.sleep(0.02)
        assert seen and seen[0]["output"]["run_id"] == "run-live"
        assert inbox.get("proc1")["state"] == "replied"
    finally:
        worker.stop()


def test_new_and_change_orders_keep_run_id_and_larkspur_product():
    got = []

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if not got:
                return _jsonrpc(message["id"], {"items": [
                    {"message_id": "n1", "kind": "call", "tool": "submit_order",
                     "arguments": {"kind": "new_product", "order_id": "larkspur-order-1", "run_id": "run-lark", "product_id": "prod-larkspur-order-1"}},
                    {"message_id": "n2", "kind": "call", "tool": "submit_order",
                     "arguments": {"kind": "change", "order_id": "larkspur-change-1", "run_id": "run-lark", "product_id": "prod-larkspur-order-1"}},
                ]})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            got.append(message["params"]["arguments"])
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and len(got) < 2:
            time.sleep(0.02)
        ids = {row["message_id"]: row["output"] for row in got}
        assert ids["n1"]["run_id"] == "run-lark" and ids["n1"]["order_id"] == "larkspur-order-1"
        assert ids["n2"]["order_id"] == "larkspur-change-1"
    finally:
        worker.stop()


def test_unknown_tool_and_invalid_order_become_error_replies():
    replies = {}

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if "u1" not in replies and "seen" not in replies:
                replies["seen"] = True
                return _jsonrpc(message["id"], {"item": {"message_id": "u1", "kind": "call", "tool": "nope", "arguments": {}}})
            if "u2" not in replies:
                return _jsonrpc(message["id"], {"item": {"message_id": "u2", "kind": "call", "tool": "submit_order", "arguments": ["bad"]}})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            replies[message["params"]["arguments"]["message_id"]] = message["params"]["arguments"]
        return _jsonrpc(message["id"], {})

    def tool(name, args):
        if name == "nope":
            raise KeyError(name)
        return {"accepted": True}

    worker = _worker(on_tool, call_tool=tool)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and ("u1" not in replies or "u2" not in replies):
            time.sleep(0.02)
        assert "error" in replies["u1"]
        assert "error" in replies["u2"]
    finally:
        worker.stop()


def test_database_write_failure_does_not_ack_or_drop_the_message(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    fails = {"n": 0}

    class Flaky(InboxStore):
        def persist(self, item):
            fails["n"] += 1
            if fails["n"] == 1:
                raise RuntimeError("disk full")
            return super().persist(item)

    replies, acked = [], []

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if not replies:
                return _jsonrpc(message["id"], {"item": {"message_id": "db1", "kind": "health"}})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_inbox_ack":
            acked.append(message["params"]["arguments"]["message_id"])
        if name == "endpoint_reply":
            replies.append(message["params"]["arguments"])
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool, inbox=Flaky(db))
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and not replies:
            time.sleep(0.02)
        assert fails["n"] >= 2
        assert replies and replies[0]["message_id"] == "db1"
        assert acked == ["db1"]
        assert all(t.is_alive() for t in worker.threads)
    finally:
        worker.stop()


def test_nested_ok_data_envelope_is_unwrapped_by_the_mcp_client():
    seen = []

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next" and not seen:
            seen.append("item")
            return _jsonrpc(message["id"], {"ok": True, "data": {"item": {
                "message_id": "nest1", "kind": "call", "tool": "describe", "arguments": {},
            }}})
        if name == "endpoint_reply":
            seen.append(message["params"]["arguments"]["message_id"])
        return _jsonrpc(message["id"], {"ok": True, "data": {"item": None}} if name == "endpoint_inbox_next" else {})

    worker = _worker(on_tool)
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and "nest1" not in seen:
            time.sleep(0.02)
        assert "nest1" in seen
    finally:
        worker.stop()


def test_inbox_error_envelope_backs_off_and_keeps_the_poller_alive():
    n = {"i": 0}

    def on_tool(message):
        if message["params"]["name"] == "endpoint_inbox_next":
            n["i"] += 1
            if n["i"] == 1:
                return _jsonrpc(message["id"], {"error": {"code": "internal"}})
            return _jsonrpc(message["id"], {"item": None})
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool)
    worker.sleep = lambda s: time.sleep(0.01)
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and worker.stats.get("empty", 0) < 1:
            time.sleep(0.02)
        assert worker.stats.get("malformed", 0) >= 1
        assert worker.stats.get("empty", 0) >= 1
        assert worker.health()["poller_alive"] is True
    finally:
        worker.stop()


def test_read_timeout_keeps_the_poller_alive():
    n = {"i": 0}

    def handle(req):
        n["i"] += 1
        if n["i"] == 1:
            raise httpx.ReadTimeout("slow", request=req)
        message = json.loads(req.content)
        if message.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {}})
        if "id" not in message:
            return httpx.Response(202)
        return _jsonrpc(message["id"], {"item": None})

    worker = RelayWorker(
        "https://relay.example/mcp", "k", lambda *a: {}, lambda *a: {}, lambda: None, wait_s=0, sleep=lambda s: time.sleep(0.01),
        client_factory=lambda: McpWorld("https://relay.example/mcp", "k", client=httpx.Client(transport=httpx.MockTransport(handle)), sleep=lambda s: None),
    )
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and worker.stats.get("empty", 0) < 1:
            time.sleep(0.02)
        assert worker.stats["errors"] >= 1
        assert worker.stats.get("empty", 0) >= 1
        assert all(t.is_alive() for t in worker.threads)
    finally:
        worker.stop()


def test_session_expiration_reconnects_and_keeps_polling():
    inits = {"n": 0}

    def handle(req):
        message = json.loads(req.content)
        if message.get("method") == "initialize":
            inits["n"] += 1
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {}},
                                  headers={"mcp-session-id": f"s{inits['n']}"})
        if "id" not in message:
            return httpx.Response(202)
        if req.headers.get("mcp-session-id") == "s1" and message.get("method") == "tools/call":
            return httpx.Response(404)
        return _jsonrpc(message["id"], {"item": None})

    worker = RelayWorker(
        "https://relay.example/mcp", "k", lambda *a: {}, lambda *a: {}, lambda: None, wait_s=0, sleep=lambda s: time.sleep(0.01),
        client_factory=lambda: McpWorld("https://relay.example/mcp", "k", client=httpx.Client(transport=httpx.MockTransport(handle)), sleep=lambda s: None),
    )
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and worker.stats.get("empty", 0) < 1:
            time.sleep(0.02)
        assert inits["n"] >= 2
        assert worker.stats.get("empty", 0) >= 1
        assert worker.health()["poller_alive"] is True
    finally:
        worker.stop()


def test_concurrent_messages_are_both_processed(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    got = []
    lock = threading.Lock()

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if not got:
                return _jsonrpc(message["id"], {"items": [
                    {"message_id": "c-a", "kind": "call", "tool": "deliver", "arguments": {"request_id": "a"}},
                    {"message_id": "c-b", "kind": "call", "tool": "deliver", "arguments": {"request_id": "b"}},
                ]})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            with lock:
                got.append(message["params"]["arguments"]["message_id"])
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool, inbox=inbox)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and len(got) < 2:
            time.sleep(0.02)
        assert set(got) == {"c-a", "c-b"}
        assert inbox.get("c-a")["state"] == "replied"
        assert inbox.get("c-b")["state"] == "replied"
    finally:
        worker.stop()


def test_restart_resumes_persisted_and_acknowledged_messages(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    inbox.persist({"message_id": "ack1", "kind": "call", "tool": "submit_order",
                   "arguments": {"order_id": "larkspur-order-1", "run_id": "run-ack", "product_id": "prod-larkspur-order-1"}})
    inbox.set_state("ack1", "acknowledged")
    inbox.persist({"message_id": "per1", "kind": "call", "tool": "describe", "arguments": {}})
    seen = []

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            seen.append(message["params"]["arguments"])
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool, inbox=inbox)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and len(seen) < 2:
            time.sleep(0.02)
        ids = {row["message_id"]: row for row in seen}
        assert ids["ack1"]["output"]["run_id"] == "run-ack"
        assert "per1" in ids
        assert inbox.get("ack1")["state"] == "replied"
        assert inbox.get("per1")["state"] == "replied"
    finally:
        worker.stop()


def test_duplicate_after_successful_reply_resends_without_rerunning(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    runs = {"n": 0}
    replies = {"n": 0}
    offered = {"n": 0}

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            offered["n"] += 1
            if offered["n"] <= 3:
                return _jsonrpc(message["id"], {"item": {"message_id": "dup2", "kind": "call", "tool": "submit_order",
                                                        "arguments": {"order_id": "larkspur-order-1", "run_id": "run-dup",
                                                                      "product_id": "prod-larkspur-order-1"}}})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            replies["n"] += 1
        return _jsonrpc(message["id"], {})

    def tool(name, args):
        runs["n"] += 1
        return {"accepted": True, "run_id": args.get("run_id")}

    worker = _worker(on_tool, inbox=inbox, call_tool=tool)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and replies["n"] < 2:
            time.sleep(0.02)
        assert runs["n"] == 1
        assert replies["n"] >= 2
        assert inbox.get("dup2")["state"] == "replied"
    finally:
        worker.stop()


def test_ack_read_timeout_still_processes_the_persisted_message(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    acks = {"n": 0}
    runs = {"n": 0}
    replied = threading.Event()

    def handle(req):
        message = json.loads(req.content)
        if message.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {}})
        if "id" not in message:
            return httpx.Response(202)
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if inbox.get("ack-to") is None:
                return _jsonrpc(message["id"], {"item": {"message_id": "ack-to", "kind": "call", "tool": "deliver",
                                                        "arguments": {"request_id": "r-ack", "product_id": "prod-larkspur-order-1"}}})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_inbox_ack":
            acks["n"] += 1
            if acks["n"] == 1:
                raise httpx.ReadTimeout("ack slow", request=req)
        if name == "endpoint_reply":
            replied.set()
        return _jsonrpc(message["id"], {})

    def tool(name, args):
        runs["n"] += 1
        return {"status": "handled", "product_id": args.get("product_id")}

    client = httpx.Client(transport=httpx.MockTransport(handle))
    worker = RelayWorker(
        "https://relay.example/mcp", "swrelay.v1.secret", tool, lambda *a: {}, lambda: None,
        client_factory=lambda: McpWorld("https://relay.example/mcp", "swrelay.v1.secret", client=client, sleep=lambda s: None),
        wait_s=0, sleep=lambda s: None, inbox=inbox,
    )
    worker.start()
    try:
        assert replied.wait(3)
        deadline = time.time() + 2
        while time.time() < deadline and (inbox.get("ack-to") or {}).get("state") != "replied":
            time.sleep(0.02)
        assert runs["n"] == 1
        assert inbox.get("ack-to")["state"] == "replied"
        assert acks["n"] >= 1
    finally:
        worker.stop()


def test_persist_records_received_then_persisted(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    row = inbox.persist({"message_id": "st1", "kind": "call", "tool": "submit_order",
                         "arguments": {"order_id": "larkspur-order-1", "run_id": "01a28e97-686b-742b-8d9f-a7e2bc42fda7",
                                       "product_id": "prod-larkspur-order-1"}})
    assert row["state"] == "persisted"
    stored = inbox.get("st1")
    assert stored["item"]["arguments"]["run_id"] == "01a28e97-686b-742b-8d9f-a7e2bc42fda7"
    assert stored["item"]["arguments"]["product_id"] == "prod-larkspur-order-1"


def test_failed_reply_is_retried_after_restart(tmp_path):
    db = Db(str(tmp_path / "inbox.sqlite3"))
    inbox = InboxStore(db)
    item = {"message_id": "fr1", "kind": "call", "tool": "deliver", "arguments": {"request_id": "z"}}
    inbox.persist(item)
    inbox.set_state("fr1", "reply_pending", reply={"message_id": "fr1", "output": {"status": "handled"}}, error="reply_exhausted")
    sent = []

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            sent.append(message["params"]["arguments"])
        return _jsonrpc(message["id"], {})

    worker = _worker(on_tool, inbox=inbox, call_tool=lambda *a: (_ for _ in ()).throw(AssertionError("must not rerun")))
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and not sent:
            time.sleep(0.02)
        assert sent and sent[0]["message_id"] == "fr1"
        assert inbox.get("fr1")["state"] == "replied"
    finally:
        worker.stop()


def test_larkspur_order_keeps_model_gateway_and_run_id():
    got = []

    def on_tool(message):
        name = message["params"]["name"]
        if name == "endpoint_inbox_next":
            if not got:
                return _jsonrpc(message["id"], {"item": {
                    "message_id": "gw1", "kind": "call", "tool": "submit_order",
                    "arguments": {
                        "kind": "new_product", "order_id": "larkspur-order-1",
                        "run_id": "01a28e97-686b-742b-8d9f-a7e2bc42fda7",
                        "product_id": "prod-larkspur-order-1",
                        "model_gateway": {"base_url": "https://openrouter.ai/api/v1", "protocol": "openai_chat"},
                    },
                }})
            return _jsonrpc(message["id"], {"item": None})
        if name == "endpoint_reply":
            got.append(message["params"]["arguments"])
        return _jsonrpc(message["id"], {})

    def tool(name, args):
        return {"accepted": True, "run_id": args.get("run_id"), "product_id": args.get("product_id"),
                "gateway": (args.get("model_gateway") or {}).get("protocol")}

    worker = _worker(on_tool, call_tool=tool)
    worker.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and not got:
            time.sleep(0.02)
        assert got[0]["output"]["run_id"] == "01a28e97-686b-742b-8d9f-a7e2bc42fda7"
        assert got[0]["output"]["product_id"] == "prod-larkspur-order-1"
        assert got[0]["output"]["gateway"] == "openai_chat"
    finally:
        worker.stop()
