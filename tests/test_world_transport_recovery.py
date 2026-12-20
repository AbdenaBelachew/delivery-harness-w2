"""World MCP transport recovery and failed-run lifecycle. Mocks only; no live Sim Hours traffic."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from harness.api.main import create_app
from harness.core.db import Db
from harness.core.jobs import JobStore
from harness.delivery.discovery import discover
from harness.world.client import McpWorld, WorldError
from test_factory_contract import CFG, ORDER, call
from test_pipeline import mkorder, mkpipe, state


VIEW = {"client": "Halden", "brief": "Refund desk", "people": [
    {"id": "rosa", "name": "Rosa", "role": "head of ops"},
    {"id": "fin", "name": "Fin", "role": "finance controller"},
    {"id": "sec", "name": "Sec", "role": "security and IT"},
]}


def _rpc(req):
    return json.loads(req.content)


def _ok(rid, result=None, headers=None):
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": {} if result is None else result},
                          headers=headers or {})


def _tool_result(rid, data):
    return _ok(rid, {"structuredContent": data, "content": []})


def world(handler, **kw):
    return McpWorld("https://w/mcp", "factory-secret",
                    client=httpx.Client(transport=httpx.MockTransport(handler)),
                    sleep=lambda s: None, **kw)


def mcp_server(*, fail_view=0, fail_exc=None, fail_status=None, ask_fail=None, sessions=None):
    """Minimal world MCP. fail_view counts tools/call view failures before success."""
    state = {"view_fails": 0, "inits": 0, "asks": 0, "views": 0, "asks_seen": []}
    sessions = sessions if sessions is not None else state

    def handler(req):
        message = _rpc(req)
        method = message.get("method")
        if method == "initialize":
            state["inits"] += 1
            sid = f"s{state['inits']}"
            sessions["session"] = sid
            return _ok(message["id"], headers={"mcp-session-id": sid})
        if "id" not in message:
            return httpx.Response(202)
        if method == "tools/list":
            return _ok(message["id"], {"tools": [{"name": "view"}]})
        name = (message.get("params") or {}).get("name")
        if name == "view":
            state["views"] += 1
            if fail_exc and state["view_fails"] < fail_view:
                state["view_fails"] += 1
                raise fail_exc("cut", request=req)
            if fail_status and state["view_fails"] < fail_view:
                state["view_fails"] += 1
                return httpx.Response(fail_status)
            return _tool_result(message["id"], VIEW)
        if name == "ask_person":
            state["asks"] += 1
            args = (message.get("params") or {}).get("arguments") or {}
            state["asks_seen"].append(args)
            if ask_fail:
                raise ask_fail("cut", request=req)
            return _tool_result(message["id"], {"reply": "Refunds within 30 days need a receipt."})
        if name in ("mark_build_complete", "report_change_live", "practice_reset"):
            state[name] = state.get(name, 0) + 1
            if ask_fail:
                raise ask_fail("cut", request=req)
            return _tool_result(message["id"], {"ok": True})
        return _tool_result(message["id"], {})

    handler.state = state
    return handler


def test_remote_protocol_error_during_initial_view_is_retried_then_succeeds():
    handler = mcp_server(fail_view=1, fail_exc=httpx.RemoteProtocolError)
    w = world(handler, retries=4)
    assert w.view()["client"] == "Halden"
    assert handler.state["views"] == 2
    assert handler.state["inits"] >= 2


def test_successful_recovery_after_transient_connection_interruption():
    handler = mcp_server(fail_view=1, fail_exc=httpx.ConnectError)
    w = world(handler, retries=4)
    brief = w.brief("o1")
    assert brief["client"] == "Halden" and brief["people"]
    assert handler.state["views"] == 2


def test_repeated_connection_failure_exhausts_retry_limit():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        raise httpx.ConnectError("down", request=req)

    with pytest.raises(WorldError) as exc:
        world(handler, retries=3).view()
    assert calls["n"] == 3
    assert exc.value.code == "ConnectError"
    assert "factory-secret" not in str(exc.value)


def test_session_reset_and_reinitialization_after_protocol_error():
    handler = mcp_server(fail_view=1, fail_exc=httpx.RemoteProtocolError)
    w = world(handler, retries=4)
    w.view()
    assert w._ready is True
    assert w._session == f"s{handler.state['inits']}"
    assert handler.state["inits"] == 2


def test_read_only_view_retries_read_error_and_503():
    handler = mcp_server(fail_view=1, fail_exc=httpx.ReadError)
    assert world(handler, retries=3).view()["brief"] == "Refund desk"
    handler503 = mcp_server(fail_view=2, fail_status=503)
    assert world(handler503, retries=4).view()["client"] == "Halden"
    assert handler503.state["views"] == 3


def test_mutating_ask_person_is_not_blindly_retried_after_protocol_error():
    handler = mcp_server(ask_fail=httpx.RemoteProtocolError)
    w = world(handler, retries=4)
    w.view()
    with pytest.raises(WorldError) as exc:
        w.ask("o1", "rosa", "What is the refund window?")
    assert handler.state["asks"] == 1
    assert exc.value.code == "RemoteProtocolError"
    assert "remote outcome unknown" in str(exc.value)


def test_mutating_transport_error_does_not_claim_the_call_never_ran():
    seen = {"n": 0}

    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize":
            return _ok(message["id"], headers={"mcp-session-id": "s1"})
        if "id" not in message:
            return httpx.Response(202)
        name = (message.get("params") or {}).get("name")
        if name == "view":
            return _tool_result(message["id"], VIEW)
        seen["n"] += 1
        raise httpx.ReadError("broken", request=req)

    w = world(handler, retries=4)
    with pytest.raises(WorldError) as exc:
        w.call_tool("payments_refund", {"order_id": "o1", "amount": 100, "reason": "x", "idempotency_key": "k"})   # a tool not declared repeat-safe
    assert seen["n"] == 1
    assert "remote outcome unknown" in str(exc.value)
    assert exc.value.code == "ReadError"


def test_mark_build_complete_is_declared_repeat_safe_so_an_ambiguous_failure_is_retried():
    seen = {"n": 0}

    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize":
            return _ok(message["id"], headers={"mcp-session-id": "s1"})
        if "id" not in message:
            return httpx.Response(202)
        name = (message.get("params") or {}).get("name")
        if name == "view":
            return _tool_result(message["id"], VIEW)
        seen["n"] += 1
        if seen["n"] < 3:
            raise httpx.ReadError("broken", request=req)
        return _tool_result(message["id"], {"accepted": True})

    assert world(handler, retries=4).mark_build_complete("o1", {"version": "1.0.0"}) == {"accepted": True}
    assert seen["n"] == 3


def test_failed_job_marks_its_run_terminal():
    db = Db()

    def pipeline(oid):
        with db.lock:
            db.conn.execute("UPDATE orders SET state='failed', updated_at='t' WHERE order_id=?", (oid,))
            db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES ('order_failed',?,?,?)",
                            (oid, "WorldError: world unavailable: RemoteProtocolError", "t"))

    app = create_app(CFG, db, pipeline=pipeline)
    c = TestClient(app)
    assert call(c, "submit_order", ORDER)["structuredContent"]["accepted"]
    job = app.state.jobs.get("o1", "r1")
    assert job["state"] == "failed"
    assert app.state.jobs.run_state("r1") == "ended"
    assert app.state.jobs.run_open("r1") is False


def test_order_job_and_run_status_stay_consistent_after_failure():
    db = Db()

    def pipeline(oid):
        with db.lock:
            db.conn.execute("UPDATE orders SET state='failed', updated_at='t2' WHERE order_id=?", (oid,))
            db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES ('order_failed',?,?,?)",
                            (oid, "WorldError: world unavailable: RemoteProtocolError", "t2"))

    app = create_app(CFG, db, pipeline=pipeline)
    c = TestClient(app)
    call(c, "submit_order", ORDER)
    order_state = db.conn.execute("SELECT state, updated_at FROM orders WHERE order_id='o1'").fetchone()
    job = app.state.jobs.get("o1", "r1")
    run = db.conn.execute("SELECT state, updated_at FROM runs WHERE run_id='r1'").fetchone()
    assert order_state[0] == "failed" and order_state[1]
    assert job["state"] == "failed" and job["evidence"] == "failed"
    assert run[0] == "ended" and run[1]
    audit = db.conn.execute("SELECT detail FROM audit_events WHERE kind='order_failed' AND ref='o1'").fetchone()[0]
    assert "RemoteProtocolError" in audit


def test_duplicate_order_submission_after_failure_is_idempotent():
    db = Db()
    runs = []

    def pipeline(oid):
        runs.append(oid)
        with db.lock:
            db.conn.execute("UPDATE orders SET state='failed', updated_at='t' WHERE order_id=?", (oid,))

    app = create_app(CFG, db, pipeline=pipeline)
    c = TestClient(app)
    first = call(c, "submit_order", ORDER)["structuredContent"]
    second = call(c, "submit_order", {**ORDER, "request_text": "changed"})["structuredContent"]
    assert first == second == {"accepted": True, "product_id": "prod-o1", "message": "order accepted"}
    assert runs == ["o1"]
    assert db.conn.execute("SELECT count(*) FROM orders WHERE order_id='o1'").fetchone()[0] == 1
    assert app.state.jobs.get("o1", "r1")["attempts"] == 1


def test_order_status_after_failure_matches_factory_contract():
    db = Db()

    def pipeline(oid):
        with db.lock:
            db.conn.execute("UPDATE orders SET state='failed', updated_at='t' WHERE order_id=?", (oid,))
            db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES ('order_failed',?,?,?)",
                            (oid, "WorldError: world unavailable: RemoteProtocolError", "t"))

    app = create_app(CFG, db, pipeline=pipeline)
    c = TestClient(app)
    call(c, "submit_order", ORDER)
    status = call(c, "order_status", {"order_id": "o1"})["structuredContent"]
    assert status["state"] == "failed"
    assert "release" not in status
    assert "RemoteProtocolError" in status["note"]
    assert "factory-secret" not in json.dumps(status)


def test_recover_closes_a_failed_run_left_active():
    db = Db()
    jobs = JobStore(db)
    jobs.activate_run("r-stale", "2026-12-31T00:00:00Z")
    jobs.enqueue("o-stale", "r-stale", "new")
    assert jobs.claim("o-stale", "r-stale")
    jobs.finish("o-stale", "r-stale", "failed", "RemoteProtocolError")
    assert jobs.run_state("r-stale") == "active"
    jobs.recover()
    assert jobs.run_state("r-stale") == "ended"
    assert jobs.get("o-stale", "r-stale")["state"] == "failed"


def test_successful_view_recovery_continues_discovery(tmp_path):
    handler = mcp_server(fail_view=1, fail_exc=httpx.RemoteProtocolError)
    mcp = world(handler, retries=4)
    db = Db()
    mkorder(db, "o1")
    mold = discover(db, mcp, "o1", "prod-o1", "build refund desk", conv_dir=str(tmp_path), sleep=lambda s: None)
    assert handler.state["views"] >= 2
    assert handler.state["asks"] >= 1
    assert not mold.validate()
    assert db.conn.execute("SELECT count(*) FROM discovery_log WHERE order_id='o1'").fetchone()[0] >= 1


def test_pipeline_records_discover_failure_when_view_never_recovers(tmp_path):
    def handler(req):
        message = _rpc(req)
        if message.get("method") == "initialize":
            return _ok(message["id"], headers={"mcp-session-id": "s1"})
        if "id" not in message:
            return httpx.Response(202)
        raise httpx.RemoteProtocolError("cut", request=req)

    p, db, _ = mkpipe(tmp_path)
    p.world_factory = lambda payload: world(handler, retries=2)
    mkorder(db, "check-order-1", world={"mcp_url": "https://w/mcp", "factory_token": "factory-secret",
                                        "app_token": "app", "expires_at": "2026-12-31T00:00:00Z"})
    p.run_order("check-order-1")
    assert state(db, "check-order-1") == "failed"
    row = db.conn.execute("SELECT stage,outcome,error FROM stage_ledger WHERE order_id='check-order-1'").fetchone()
    assert row[0] == "DISCOVER" and row[1] == "failed" and "RemoteProtocolError" in (row[2] or "")
    detail = db.conn.execute("SELECT detail FROM audit_events WHERE ref='check-order-1' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "RemoteProtocolError" in detail
