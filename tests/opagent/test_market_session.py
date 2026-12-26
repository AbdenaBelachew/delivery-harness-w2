"""The four Sim Hours operator@1.0.0 session tools (start_session, deliver, status, stop). LOCAL tests: a fake relay client, the real system, SQLite.
They prove what the handlers DO (durable, idempotent records, the event bus, the kill switch). They do NOT prove the Sim Hours contract: the output schemas of these tools are UNVERIFIED."""
import json

import pytest
from fastapi.testclient import TestClient

from operator_agent import relay as relay_mod
from operator_agent.api.app import Settings, create_app
from operator_agent.assemble import build
from operator_agent.db import OpDb
from operator_agent.evals.cases import DictMarket, PROFILE, new_system
from operator_agent.policy.engine import Action
from operator_agent.relay import OperatorRelay
from operator_agent.services.market_session import MarketSession, ToolInputError

KEY = "swrelay.v1.TOP-SECRET-RELAY-KEY-123456"
TOKEN = "market-session-admin-token"
SECRET_TOKEN = "eyJ-WORLD-DOOR-TOKEN-SHOULD-NEVER-BE-STORED"


def envelope(run_id="run-1", **kw):
    e = {"brief": "Sell the pilot to the six prospects.", "client_name": "Seller Co", "goal": {"measure": "qualified_calls", "text": "book calls"}, "run_id": run_id, "virtual_now": "2026-01-05T09:00:00+00:00",
         "world": {"mcp_url": "https://sim.example.test/api/mcp/runs/x", "expires_at": "2026-01-30T00:00:00+00:00", "factory_token": SECRET_TOKEN, "headers": {"Authorization": "Bearer " + SECRET_TOKEN}}}
    e.update(kw)
    return e


def routed(s, event_id):
    return json.loads(s.db.one("SELECT result FROM op_operations WHERE idem_key LIKE ?", (f"delivery:%:{event_id}",))[0])["routed"]


def rows(s, kind):
    return s.db.one("SELECT COUNT(*) FROM op_operations WHERE kind=?", (kind,))[0]


class _NoNetworkClient:
    """Stands in for the world client: these tests never open a network connection."""
    def __init__(self, *a, **k):
        pass

    def call_tool(self, name, args=None, idempotent=False):
        return {}

    def list_tools(self):
        return []

    def close(self):
        pass


def quiet_session(s, **kw):
    from operator_agent.integrations.market_door import MarketDoor
    return MarketSession(s, MarketDoor(lambda u, t, e: _NoNetworkClient()), background_discovery=False, background_operator=False, **kw)


@pytest.fixture
def ms():
    s = new_system()
    return s, quiet_session(s)


# ============================================================ start_session
def test_start_session_records_a_durable_session_and_stores_no_credentials(ms):
    s, m = ms
    out = m.start_session(envelope())
    assert out["accepted"] is True and out["run_id"] == "run-1" and rows(s, "session_start") == 1
    stored = s.db.one("SELECT request FROM op_operations WHERE kind='session_start'")[0]
    assert SECRET_TOKEN not in stored and "factory_token" not in stored and "Authorization" not in stored and "mcp_url" in stored
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='session_started'")[0] == 1
    assert SECRET_TOKEN not in json.dumps(s.db.all("SELECT detail FROM op_audit"))


def test_a_duplicate_start_returns_the_first_answer_and_records_nothing_more(ms):
    s, m = ms
    first = m.start_session(envelope()); again = m.start_session(envelope(brief="a different brief"))
    assert again == first and rows(s, "session_start") == 1


@pytest.mark.parametrize("bad", [{"run_id": ""}, {"brief": 5}, {"goal": "text"}, {"world": {}}, {"virtual_now": None}, {"client_name": ""}])
def test_an_invalid_start_envelope_is_refused_and_records_nothing(ms, bad):
    s, m = ms
    with pytest.raises(ToolInputError):
        m.start_session(envelope(**bad))
    assert rows(s, "session_start") == 0


def test_a_new_session_clears_an_earlier_sim_hours_stop_but_never_the_owners_kill_switch(ms):
    s, m = ms
    m.start_session(envelope("run-1")); m.stop({"stop_id": "s1", "reason": "end of run", "virtual_now": "x"})
    assert s.db.one("SELECT engaged FROM op_kill_switch")[0] == 1
    m.start_session(envelope("run-2"))
    assert s.db.one("SELECT engaged FROM op_kill_switch")[0] == 0                      # the stop that Sim Hours sent is cleared by the next run
    s.policy.set_kill(True, "owner engaged this")
    m.start_session(envelope("run-3"))
    assert s.db.one("SELECT engaged FROM op_kill_switch")[0] == 1                      # the owner's switch is untouched


# ============================================================ deliver
def test_deliver_queues_a_known_event_kind_once_and_a_repeat_changes_nothing(ms):
    s, m = ms
    a = m.deliver({"event_id": "e1", "kind": "price_change", "payload": {"note": "x"}, "virtual_now": "t"})
    assert a["event_id"] == "e1" and a["status"] == "accepted" and routed(s, "e1") is True
    assert s.db.one("SELECT status FROM op_events WHERE event_id='market::e1'")[0] == "queued"
    b = m.deliver({"event_id": "e1", "kind": "price_change", "payload": {"note": "x"}, "virtual_now": "t"})
    assert b == a and s.db.one("SELECT COUNT(*) FROM op_events WHERE event_id='market::e1'")[0] == 1 and rows(s, "delivery") == 1


def test_an_unknown_event_kind_is_recorded_and_honestly_reported_as_not_routed(ms):
    s, m = ms
    out = m.deliver({"event_id": "e2", "kind": "market.something_new", "payload": {"a": 1}, "virtual_now": "t"})
    assert out["event_id"] == "e2" and out["status"] == "ignored" and "Ignored unrecognized event kind" in out["summary"] and routed(s, "e2") is False
    assert rows(s, "delivery") == 1 and s.db.one("SELECT COUNT(*) FROM op_events")[0] == 0


@pytest.mark.parametrize("bad", [{"kind": "heartbeat", "virtual_now": "t"}, {"event_id": "e", "virtual_now": "t"}, {"event_id": "e", "kind": "heartbeat", "payload": [1], "virtual_now": "t"}])
def test_an_invalid_delivery_is_refused_and_records_nothing(ms, bad):
    s, m = ms
    with pytest.raises(ToolInputError):
        m.deliver(bad)
    assert rows(s, "delivery") == 0


# ============================================================ status and stop
def test_status_reports_real_state_through_the_whole_lifecycle(ms):
    s, m = ms
    assert m.status({})["state"] == "idle" and m.details()["run_id"] is None
    m.start_session(envelope()); m.deliver({"event_id": "e1", "kind": "heartbeat", "payload": {}, "virtual_now": "t"})
    st = m.details()
    assert st["state"] == "working" and m.status({})["in_flight"] == ["e1"] and st["run_id"] == "run-1" and st["events_received"] == 1 and st["events_queued"] == 1 and st["kill_switch_engaged"] is False
    m.stop({"stop_id": "s1", "reason": "done", "virtual_now": "t"})
    st = m.details()
    assert st["state"] == "stopped" and m.status({})["state"] == "stopped" and st["kill_switch_engaged"] is True and st["stops_received"] == 1


def test_stop_engages_the_real_kill_switch_so_policy_denies_everything_and_a_repeat_is_a_no_op(ms):
    s, m = ms
    assert s.policy.evaluate(Action("read_business_info", "agent-lead")).permitted
    out = m.stop({"stop_id": "s1", "reason": "end of run", "virtual_now": "t"})
    assert out["stopped"] is True and out["kill_switch_engaged"] is True
    d = s.policy.evaluate(Action("read_business_info", "agent-lead"))
    assert d.outcome == "DENY"
    again = m.stop({"stop_id": "s1", "reason": "end of run", "virtual_now": "t"})
    assert again == out and rows(s, "session_stop") == 1 and s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='kill_switch'")[0] == 1


def test_a_stop_without_an_id_or_reason_is_refused_and_does_not_engage_the_switch(ms):
    s, m = ms
    for bad in ({"reason": "r", "virtual_now": "t"}, {"stop_id": "s", "virtual_now": "t"}):
        with pytest.raises(ToolInputError):
            m.stop(bad)
    assert s.db.one("SELECT engaged FROM op_kill_switch")[0] == 0


def test_the_session_and_its_idempotency_survive_a_restart(tmp_path):
    path = str(tmp_path / "op.db")
    s = new_system(db=OpDb(path)); m = quiet_session(s)
    m.start_session(envelope()); m.deliver({"event_id": "e1", "kind": "heartbeat", "payload": {}, "virtual_now": "t"})
    s.db.conn.close()
    s2 = build(OpDb(path), market=DictMarket({"p1": PROFILE})); m2 = quiet_session(s2)
    assert m2.status({})["state"] == "working" and m2.details()["events_received"] == 1
    assert m2.start_session(envelope())["accepted"] is True and rows(s2, "session_start") == 1 and rows(s2, "delivery") == 1 and m2.deliver({"event_id": "e1", "kind": "heartbeat", "payload": {}, "virtual_now": "t"})["ack"] is True


# ============================================================ through the relay
class FakeRelayClient:
    def __init__(self, items):
        self.queue, self.calls = list(items), []

    def call_tool(self, name, args=None, **kw):
        self.calls.append((name, dict(args or {})))
        if name == "endpoint_inbox_next":
            return {"items": [self.queue.pop(0)]} if self.queue else {"items": []}
        return {"ok": True}

    def replies(self):
        return {c[1]["message_id"]: c[1] for c in self.calls if c[0] == "endpoint_reply"}


def call_item(mid, tool, args):
    return {"message_id": mid, "kind": "call", "tool": tool, "args": args}


def test_the_relay_routes_each_tool_to_its_handler_and_reports_bad_input_and_failures_safely(ms):
    s, m = ms
    boom = lambda a: (_ for _ in ()).throw(RuntimeError("secret detail " + KEY))
    items = [call_item("m1", "start_session", envelope()), call_item("m2", "deliver", {"event_id": "e1", "kind": "heartbeat", "payload": {}, "virtual_now": "t"}), call_item("m3", "status", {}),
             call_item("m4", "stop", {"stop_id": "s1", "reason": "r", "virtual_now": "t"}), call_item("m5", "start_session", {"run_id": "x"}), call_item("m6", "boom", {}), call_item("m7", "unknown_tool", {})]
    c = FakeRelayClient(items)
    r = OperatorRelay("https://relay.example.test/x", KEY, lambda: {}, client_factory=lambda: c, sleep=lambda x: None, handlers={**m.handlers(), "boom": boom})
    for _ in range(len(items)):
        r.poll_once()
    out = c.replies()
    assert out["m1"]["output"]["accepted"] is True and out["m2"]["output"]["ack"] is True and out["m3"]["output"]["state"] in ("working", "idle") and out["m4"]["output"]["stopped"] is True
    assert out["m5"]["error"]["code"] == "invalid_input" and out["m6"]["error"]["code"] == "internal_error" and KEY not in json.dumps(out["m6"]) and out["m7"]["error"]["code"] == "unsupported"
    assert "tools" in r.status() and KEY not in json.dumps(r.status())


def test_a_message_sent_again_under_a_new_message_id_is_not_acted_on_twice(ms):
    s, m = ms
    c = FakeRelayClient([call_item("a", "stop", {"stop_id": "s1", "reason": "r", "virtual_now": "t"}), call_item("b", "stop", {"stop_id": "s1", "reason": "r", "virtual_now": "t"})])
    r = OperatorRelay("https://relay.example.test/x", KEY, lambda: {}, client_factory=lambda: c, sleep=lambda x: None, handlers=m.handlers())
    r.poll_once(); r.poll_once()
    assert rows(s, "session_stop") == 1 and c.replies()["b"]["output"] == c.replies()["a"]["output"]


def test_the_service_wires_the_session_tools_to_the_real_system(monkeypatch):
    c = FakeRelayClient([call_item("s", "start_session", envelope()), call_item("d", "deliver", {"event_id": "e1", "kind": "heartbeat", "payload": {}, "virtual_now": "t"}),
                         call_item("t", "stop", {"stop_id": "s1", "reason": "end", "virtual_now": "t"})])
    monkeypatch.setattr(relay_mod, "_default_client", lambda url, key, wait: c)
    app = create_app(Settings(admin_token=TOKEN, model_provider="scripted", relay_url="https://relay.example.test/api/mcp/relay", relay_key=KEY), db=OpDb(":memory:"))
    import time
    with TestClient(app) as http:
        for _ in range(300):
            if len(c.replies()) >= 3: break
            time.sleep(0.02)
        assert set(c.replies()) == {"s", "d", "t"} and all("output" in v for v in c.replies().values())
        assert http.get("/admin/kill-switch", headers={"Authorization": f"Bearer {TOKEN}"}).json()["engaged"] is True        # the stop really engaged the owner-visible kill switch
        assert http.get("/readyz").json()["relay"]["tools"] == ["deliver", "start_session", "status", "stop"]


# ============================================================ ids repeat across runs (found in practice run 2)
# (these runs have no token: the door stays closed, so mail goes to the Operator's own bus)
def test_the_same_event_and_stop_ids_in_a_second_run_are_new_work_not_a_repeat_of_the_first_run(ms):
    s, m = ms
    ev = {"event_id": "p1-mail", "kind": "mail.received", "payload": {"lead_id": "p1", "body": "hi"}, "virtual_now": "t"}
    m.start_session(envelope("run-A", world={"mcp_url": "https://x"})); m.deliver(ev); m.stop({"stop_id": "p-stop-1", "reason": "end", "virtual_now": "t"})
    assert m.details()["stops_received"] == 1 and s.db.one("SELECT engaged FROM op_kill_switch")[0] == 1
    m.start_session(envelope("run-B", world={"mcp_url": "https://x"}))
    assert s.db.one("SELECT engaged FROM op_kill_switch")[0] == 0 and m.details()["events_received"] == 0 and m.details()["stops_received"] == 0
    m.deliver(ev)                                                                       # same event id, new run: processed again, queued again
    assert m.details()["events_received"] == 1 and s.db.one("SELECT COUNT(*) FROM op_events WHERE kind='customer_reply'")[0] == 2
    m.stop({"stop_id": "p-stop-1", "reason": "end", "virtual_now": "t"})
    assert s.db.one("SELECT engaged FROM op_kill_switch")[0] == 1                       # the second run's stop really engages the kill switch again
    assert m.deliver(ev)["event_id"] == "p1-mail" and rows(s, "delivery") == 2   # a repeat inside the run is still idempotent


# ============================================================ the output schemas Sim Hours staff gave (2026-12-25)
DELIVER_STATUSES = {"handled", "deferred", "ignored", "accepted"}
STATE_VALUES = {"working", "idle", "stopped", "restarting"}


def decimals(v):
    """Every non-integer number in a reply. Sim Hours cannot store one: it saved our deliver replies as empty and graded them wrong_outcome (staff, 2026-12-26)."""
    if isinstance(v, dict):
        return [x for y in v.values() for x in decimals(y)]
    if isinstance(v, list):
        return [x for y in v for x in decimals(y)]
    return [v] if isinstance(v, float) else []


def test_no_session_tool_reply_carries_a_decimal_number(ms):
    s, m = ms
    replies = [m.start_session(envelope()), m.deliver({"event_id": "e1", "kind": "tick", "payload": {"day": 1}, "virtual_now": "t"}), m.status({}), m.stop({"stop_id": "s1", "reason": "end", "virtual_now": "t"})]
    assert [decimals(r) for r in replies] == [[]] * 4


def assert_deliver_schema(r, event_id):
    assert set(r) == {"event_id", "status", "ack", "summary", "usage"} and r["event_id"] == event_id and r["status"] in DELIVER_STATUSES and r["ack"] is True
    assert isinstance(r["summary"], str) and len(r["summary"]) <= 2000
    assert set(r["usage"]) == {"prompt_tokens", "completion_tokens"} and all(type(v) is int for v in r["usage"].values())
    assert decimals(r) == []


def test_deliver_matches_the_staff_schema_for_every_kind_and_the_check_example(ms):
    s, m = ms
    m.start_session(envelope())
    r = m.deliver({"event_id": "check-event_id", "kind": "check-kind", "payload": {}, "virtual_now": "t"})
    assert_deliver_schema(r, "check-event_id") and r["status"] == "ignored" and r["summary"] == "Ignored unrecognized event kind 'check-kind'."
    for i, (kind, payload) in enumerate([("mail.received", {"lead_id": "p1", "body": "hi"}), ("mail.received", {"subject": "no id"}), ("owner.changed", {"new_rule": "x"}), ("tick", {"day": 1}),
                                         ("customer_reply", {"prospect_id": "p"}), ("x" * 5000, {})]):
        out = m.deliver({"event_id": f"k{i}", "kind": kind, "payload": payload, "virtual_now": "t"})
        assert_deliver_schema(out, f"k{i}")
    assert m.deliver({"event_id": "k0", "kind": "mail.received", "payload": {"lead_id": "p1", "body": "hi"}, "virtual_now": "t"})["status"] == "ignored"     # no sender: the operator reports it ignored, it does not guess a person
    assert m.deliver({"event_id": "k2", "kind": "owner.changed", "payload": {}, "virtual_now": "t"})["status"] == "deferred"            # not applied yet: said plainly


def test_a_retry_returns_the_cached_reply_exactly(ms):
    s, m = ms
    m.start_session(envelope())
    first = m.deliver({"event_id": "e1", "kind": "mail.received", "payload": {"lead_id": "p1", "body": "hi"}, "virtual_now": "t"})
    again = m.deliver({"event_id": "e1", "kind": "mail.received", "payload": {"lead_id": "p1", "body": "different"}, "virtual_now": "t2"})
    assert json.dumps(again, sort_keys=True) == json.dumps(first, sort_keys=True) and rows(s, "delivery") == 1


def test_a_busy_operator_does_not_hold_back_a_reply_and_the_waiting_approval_is_finished_later():
    import threading
    from operator_agent.integrations.market_door import MarketDoor
    from tests.opagent.test_market_operator import NEEDS, FakeDoor
    s = new_system(); d = FakeDoor(); d.owner_says = NEEDS
    m = MarketSession(s, MarketDoor(lambda u, t, e: d), background_discovery=False)
    m.start_session(envelope(world={"mcp_url": "https://x", "operator_token": "T"}))
    m.deliver({"event_id": "p1-mail", "kind": "mail.received", "payload": {"lead_id": "p1", "from_person": "p1_cto", "subject": "Pilot", "body": "Please order the pilot for week-2."}, "virtual_now": "t"})
    assert m.operator.in_flight("run-1") == ["p1-mail"]                      # waiting for the owner's approval
    d.approval = "approved"

    held, release = threading.Event(), threading.Event()

    def busy():                                                              # stands for the session-start owner round, which holds the lock while it asks
        with m.operator._lock:
            held.set()
            release.wait(10)

    replies = []
    holder = threading.Thread(target=busy, daemon=True)
    delivery = threading.Thread(target=lambda: replies.append(m.deliver({"event_id": "e2", "kind": "something.else", "virtual_now": "t"})), daemon=True)     # needs no lock for its own work
    holder.start()
    assert held.wait(5)
    try:
        delivery.start()
        delivery.join(3)
        assert not delivery.is_alive() and replies[0]["event_id"] == "e2"    # answered while the lock is still held
        assert "crm_submit_delivery_order" not in d.tools()                  # the approval check was skipped, not run alongside the holder
    finally:
        release.set()
        holder.join(5)
        delivery.join(5)
    m.operator.poll("run-1")                                                 # the next check (the 4 s poller) finishes it
    assert d.of("crm_submit_delivery_order")[0]["approval_id"] == "apr-1" and m.operator.in_flight("run-1") == []


def test_status_matches_the_staff_schema_with_strings_only_in_in_flight(ms):
    s, m = ms
    st = m.status({})
    assert set(st) == {"state", "in_flight", "memory_version"} and st["state"] in STATE_VALUES and st["in_flight"] == [] and isinstance(st["memory_version"], str)
    m.start_session(envelope()); m.deliver({"event_id": "e1", "kind": "heartbeat", "payload": {}, "virtual_now": "t"})
    st = m.status({})
    assert st["state"] == "working" and st["in_flight"] == ["e1"] and all(isinstance(x, str) for x in st["in_flight"])
    m.stop({"stop_id": "s1", "reason": "end", "virtual_now": "t"})
    assert m.status({})["state"] == "stopped"


def test_a_reply_cached_in_an_older_invalid_shape_is_replaced_not_replayed(ms):
    s, m = ms
    m.start_session(envelope())
    now = "2026-01-01T00:00:00+00:00"
    s.db.execute("INSERT INTO op_operations (op_id, kind, idem_key, state, request, external_ref, result, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("old", "delivery", "delivery:run-1:e1", "complete", "{}", None, json.dumps({"accepted": True, "event_id": "e1", "reply": {"ok": True}}), now, now))
    r = m.deliver({"event_id": "e1", "kind": "tick", "payload": {}, "virtual_now": "t"})
    assert_deliver_schema(r, "e1") and rows(s, "delivery") == 1
    assert m.deliver({"event_id": "e1", "kind": "tick", "payload": {}, "virtual_now": "t"}) == r


def test_reply_first_mode_answers_accepted_then_does_the_work_in_order_and_stop_drops_what_is_queued(monkeypatch):
    import time
    from operator_agent.integrations.market_door import MarketDoor
    from operator_agent.services.market_session import MarketSession
    from tests.opagent.test_market_operator import FakeDoor
    monkeypatch.setenv("OPERATOR_MARKET_REPLY_FIRST", "1")
    s = new_system(); d = FakeDoor()
    m = MarketSession(s, MarketDoor(lambda u, t, e: d), background_discovery=False)
    assert m.reply_first
    m.start_session({"brief": "b", "client_name": "c", "goal": {"measure": "m", "text": "t"}, "run_id": "run-1", "virtual_now": "t", "world": {"mcp_url": "https://x", "operator_token": "T"}})
    r = m.deliver({"event_id": "p3-airgap", "kind": "mail.received", "payload": {"lead_id": "p3", "from_person": "p3_sec", "subject": "Air-gapped?", "body": "Do you support air-gapped on-prem?"}, "virtual_now": "t"})
    assert r["status"] == "accepted" and "working on it" in r["summary"]
    for _ in range(40):
        if "crm_upsert_lead" in d.tools():
            break
        time.sleep(0.1)
    assert d.tools()[-2:] == ["world_channel_send", "crm_upsert_lead"]
    m.stop({"stop_id": "s1", "reason": "end", "virtual_now": "t"})
