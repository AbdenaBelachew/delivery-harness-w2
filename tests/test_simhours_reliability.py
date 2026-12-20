"""Sim Hours reliability regressions. Mocks only; no live run and no relay key."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from harness.api.main import create_app
from harness.core.config import Config
from harness.core.db import Db
from harness.core.jobs import JobStore
from harness.product.refund_desk import RefundDesk
from harness.product.services import Services
from harness.world.client import BACKOFF_S, McpWorld, WorldError
from harness.world.relay import RelayWorker
from sw import headers
from test_factory_contract import CFG, ORDER, S, call
from test_refund_desk import FakeWorld


def _serve(app):
    import socket
    import uvicorn
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 3
    while time.time() < deadline and not server.started:
        time.sleep(0.02)
    assert server.started
    return server, port


def _post_submit(port, body):
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "submit_order", "arguments": body}}).encode()
    return httpx.post(f"http://127.0.0.1:{port}/mcp", content=raw, headers=headers(S, raw), timeout=5)


def test_submit_order_acknowledges_before_slow_pipeline_finishes():
    started, release = threading.Event(), threading.Event()

    def slow(order_id):
        started.set()
        release.wait(3)

    app = create_app(CFG, Db(), pipeline=slow)
    server, port = _serve(app)
    try:
        t0 = time.monotonic()
        response = _post_submit(port, ORDER)
        elapsed = time.monotonic() - t0
        out = response.json()["result"]["structuredContent"]
        assert out["accepted"] is True
        assert elapsed < 2.0
        assert started.wait(2)
        job = app.state.jobs.get("o1", "r1")
        assert job and job["state"] in {"pending", "running"}
        release.set()
        deadline = time.time() + 2
        while time.time() < deadline and app.state.jobs.get("o1", "r1")["state"] != "completed":
            time.sleep(0.02)
        assert app.state.jobs.get("o1", "r1")["state"] == "completed"
    finally:
        release.set()
        server.should_exit = True


def test_change_order_acknowledges_before_slow_pipeline_finishes():
    started, release = threading.Event(), threading.Event()

    def slow(order_id):
        started.set()
        release.wait(3)

    app = create_app(CFG, Db(), pipeline=slow)
    body = {**ORDER, "order_id": "c1", "kind": "change", "product_id": "prod-o1"}
    server, port = _serve(app)
    try:
        t0 = time.monotonic()
        response = _post_submit(port, body)
        elapsed = time.monotonic() - t0
        out = response.json()["result"]["structuredContent"]
        assert out["accepted"] is True and elapsed < 2.0
        assert started.wait(2)
    finally:
        release.set()
        server.should_exit = True


def test_background_job_records_completion_evidence():
    ran = []
    app = create_app(CFG, Db(), pipeline=lambda oid: ran.append(oid))
    with TestClient(app) as client:
        call(client, "submit_order", ORDER)
        deadline = time.time() + 2
        while time.time() < deadline and not ran:
            time.sleep(0.02)
        job = app.state.jobs.get("o1", "r1")
        assert ran == ["o1"]
        assert job["state"] == "completed" and job["evidence"]


def test_restart_recovers_pending_and_interrupted_jobs(tmp_path):
    path = str(tmp_path / "harness.sqlite3")
    db = Db(path)
    now = "2026-12-19T00:00:00+00:00"
    db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)",
                    ("o1", "new", "building", json.dumps(ORDER), now, now))
    JobStore(db).enqueue("o1", "r1", "new")
    db.conn.execute("UPDATE jobs SET state='running' WHERE order_id='o1'")
    ran = []
    app = create_app(CFG, Db(path), pipeline=lambda oid: ran.append(oid))
    with TestClient(app):
        deadline = time.time() + 2
        while time.time() < deadline and not ran:
            time.sleep(0.02)
        assert ran == ["o1"]
        assert app.state.jobs.get("o1", "r1")["state"] == "completed"
        assert db.conn.execute("SELECT state FROM orders WHERE order_id='o1'").fetchone()[0] == "queued"


def test_duplicate_submit_does_not_start_a_second_job():
    ran = []
    app = create_app(CFG, Db(), pipeline=lambda oid: ran.append(oid))
    with TestClient(app) as client:
        call(client, "submit_order", ORDER)
        call(client, "submit_order", ORDER)
        deadline = time.time() + 2
        while time.time() < deadline and len(ran) < 1:
            time.sleep(0.02)
        time.sleep(0.1)
        assert ran == ["o1"]
        assert app.state.jobs.get("o1", "r1")["attempts"] == 1


def test_world_timeout_is_30s_and_backoff_is_2_4_8():
    sleeps = []
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(503)

    world = McpWorld("https://w/mcp", "factory", retries=4,
                     client=httpx.Client(transport=httpx.MockTransport(handler)),
                     sleep=sleeps.append)
    assert world.read_timeout == 30.0
    with pytest.raises(WorldError):
        world.view()
    assert BACKOFF_S == (2.0, 4.0, 8.0)
    assert len(sleeps) == 3
    for slept, base in zip(sleeps, BACKOFF_S):
        assert 0.5 * base <= slept <= 1.5 * base
    assert calls["n"] >= 4


def test_expired_token_makes_no_world_call():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(500)

    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    world = McpWorld("https://w/mcp", "factory", expires_at=past,
                     client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
    with pytest.raises(WorldError) as exc:
        world.view()
    assert exc.value.code == "token_expired" and calls["n"] == 0


def test_run_ended_cancels_pending_work_and_blocks_the_job():
    ran = []
    db = Db()
    app = create_app(CFG, db, pipeline=lambda oid: ran.append(oid))
    jobs = app.state.jobs
    jobs.activate_run("r1", ORDER["world"]["expires_at"])
    jobs.enqueue("o1", "r1", "new")
    jobs.end_run("r1", "ended")
    app.state  # keep app alive
    from harness.api.main import create_app as _
    # claim after end_run must refuse
    assert jobs.claim("o1", "r1") is False
    assert jobs.get("o1", "r1")["state"] == "cancelled"
    assert ran == []


def test_relay_reconnects_after_connect_error_and_keeps_one_poller():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        message = json.loads(req.content)
        if calls["n"] == 1:
            raise httpx.ConnectError("down", request=req)
        if message.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {}},
                                  headers={"mcp-session-id": "s1"})
        if "id" not in message:
            return httpx.Response(202)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"],
                                         "result": {"structuredContent": {}, "content": []}})

    worker = RelayWorker("https://relay.example/mcp", "swrelay.v1.secret", lambda *a: {}, lambda *a: {}, lambda: None,
                         client_factory=lambda: McpWorld("https://relay.example/mcp", "swrelay.v1.secret",
                                                         client=httpx.Client(transport=httpx.MockTransport(handler)),
                                                         sleep=lambda s: None),
                         wait_s=0, sleep=lambda s: None)
    worker.start()
    worker.start()
    try:
        deadline = time.time() + 2
        while time.time() < deadline and worker.stats.get("polls", 0) < 1:
            time.sleep(0.02)
        assert worker.stats.get("polls", 0) >= 1
        assert sum(1 for t in worker.threads if t.is_alive() and t.name.startswith("relay-poll")) == 1
    finally:
        worker.stop()
    assert not any(t.is_alive() and t.name.startswith("relay-") for t in threading.enumerate())


def test_deferred_ticket_is_persisted_and_completed_after_restart(tmp_path, monkeypatch):
    world = FakeWorld()
    world.order("O1", "Rain jacket", 180, "2026-12-01")
    world.ticket("T1", "too big", order="O1")
    monkeypatch.setattr(RefundDesk, "BG_EVERY_S", 0.01)
    desk = RefundDesk(Services(world), str(tmp_path / "desk"))
    payload = {"kind": "ticket.created", "ticket_id": "T1", "virtual_now": "2026-12-14T09:00:00Z", "request_id": "r-def"}
    desk._complete_later(payload)
    saved = json.loads((tmp_path / "desk" / "deferred.json").read_text(encoding="utf-8"))
    assert "T1" in saved
    RefundDesk(Services(world), str(tmp_path / "desk"))
    deadline = time.time() + 2
    while time.time() < deadline:
        left = json.loads((tmp_path / "desk" / "deferred.json").read_text(encoding="utf-8"))
        if "T1" not in left:
            break
        time.sleep(0.02)
    left = json.loads((tmp_path / "desk" / "deferred.json").read_text(encoding="utf-8"))
    assert "T1" not in left
