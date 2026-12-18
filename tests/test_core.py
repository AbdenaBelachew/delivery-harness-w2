import threading, pytest
from harness.core.idempotency import IdempotencyStore
from harness.core.approvals import Approvals
from harness.core.db import Db
from harness.delivery.mold import *
from harness.delivery.routing import *

def test_concurrent_callers_wait_instead_of_raising():
    s, n, errors = IdempotencyStore(), [], []

    def call():
        try:
            s.run_once("r1", lambda: n.append(1) or {"ok": 1})
        except Exception as exc:
            errors.append(type(exc).__name__)

    ts = [threading.Thread(target=call) for _ in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errors == [] and len(n) == 1


def test_idempotent_concurrent():
    s, n = IdempotencyStore(), []
    ts = [threading.Thread(target=lambda: s.run_once("r1", lambda: n.append(1) or {"ok": 1})) for _ in range(20)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(n) == 1
    assert s.run_once("r1", lambda: n.append(1))[1] is True

def test_crashed_op_not_rerun():
    s = IdempotencyStore()
    with pytest.raises(ZeroDivisionError): s.run_once("k", lambda: 1 / 0)
    with pytest.raises(RuntimeError): s.run_once("k", lambda: {})

def test_approval_no_exec_until_event_and_once():
    calls = []; a = Approvals(Db())
    a.request("A1", {"refund": 300}); assert calls == []
    a.handle_event("e1", "A1", True, lambda op: calls.append(op) or {"paid": 1})
    assert a.handle_event("e1", "A1", True, lambda op: calls.append(op))["status"] == "duplicate_event_ignored"
    a.handle_event("e2", "A1", True, lambda op: calls.append(op))  # different event, same approval
    assert len(calls) == 1

def test_rejected_never_executes():
    calls = []; a = Approvals(Db()); a.request("A", {})
    a.handle_event("e", "A", False, lambda op: calls.append(1)); assert not calls

def test_mold_validation_and_versioning():
    m = Mold("p", 1, (Requirement("R1", "x", "rule"),))
    assert m.validate()
    d = Default("30d", "common", "med", True)
    m2 = m.next_version([Requirement("R1", "x", "rule", default=d)], "chg")
    assert not m2.validate() and m2.version == 2 and m.version == 1 and m2.parent_version == 1

def test_routing_deterministic_and_change_record():
    r = Router()
    assert r.route("money_arithmetic", "IMPLEMENT") is None
    assert r.route("code", "PLAN") == "strong" and r.route("code", "REVIEW") == "cheap"
    assert r.route("code", "REVIEW", retries=2) == "strong"
    r.change_route(3, "mid", "cheap failed", -0.1, 5, "none"); assert r.changes[0]["previous"] == "cheap"

def test_ledger_sums():
    l = Ledger(); l.record(stage="PLAN", cost_usd=0.1); l.record(stage="IMPLEMENT", cost_usd=0.2)
    assert not l.validate(0.3, 1.0) and l.validate(0.5) and l.validate(0.3, 0.2)

def test_persistence_across_reopen(tmp_path):
    p = str(tmp_path / "h.sqlite3"); calls = []
    s = IdempotencyStore(p); s.run_once("k", lambda: calls.append(1) or {"v": 1})
    a = Approvals(Db(p)); a.request("A", {"x": 1}); a.handle_event("e1", "A", True, lambda op: calls.append(2) or {"ok": 1})
    # "restart": new objects on same file
    s2 = IdempotencyStore(p); assert s2.run_once("k", lambda: calls.append(9)) == ({"v": 1}, True)
    a2 = Approvals(Db(p))
    assert a2.status("A") == "executed"
    assert a2.handle_event("e1", "A", True, lambda op: calls.append(9))["status"] == "duplicate_event_ignored"
    assert a2.handle_event("e2", "A", True, lambda op: calls.append(9))["status"] == "already_executed"
    assert calls == [1, 2]

def test_approval_expiry_blocks_execution():
    calls = []; a = Approvals(Db()); a.request("A", {}, expires_at="2026-01-01T00:00:00+00:00")
    r = a.handle_event("e", "A", True, lambda op: calls.append(1), now="2026-02-01T00:00:00+00:00")
    assert r["status"] == "expired" and not calls
    assert a.handle_event("e2", "A", True, lambda op: calls.append(1))["status"] == "already_expired"

def test_concurrent_distinct_approval_events_execute_once():
    calls = []; a = Approvals(Db()); a.request("A", {})
    ts = [threading.Thread(target=lambda i=i: a.handle_event(f"e{i}", "A", True, lambda op: calls.append(1) or {})) for i in range(20)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(calls) == 1 and a.status("A") == "executed"

def test_unknown_approval(): assert Approvals(Db()).handle_event("e", "nope", True, lambda o: 1)["status"] == "unknown_approval"
