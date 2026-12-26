"""Steps 1 and 2 of the Market Week integration, LOCAL: the world-door client (session-scoped token, deterministic idempotency keys, closed on stop) and the translation of
mail.received / chat.message / owner.changed / tick. Payload field names and the token key are UNVERIFIED against a real run; these tests prove behaviour, not Sim Hours acceptance."""
import json

import pytest

from operator_agent.evals.cases import new_system
from operator_agent.integrations.market_door import DoorError, MarketDoor, extract_door, idempotency_key
from operator_agent.services.market_events import translate
from operator_agent.services.market_session import MarketSession

TOKEN = "WORLD-DOOR-TOKEN-MUST-NOT-LEAK"
WORLD = {"mcp_url": "https://sim.example.test/mcp/run-1", "operator_token": TOKEN, "expires_at": "2026-01-30T00:00:00+00:00"}


class FakeClient:
    def __init__(self, url, token, exp):
        self.url, self.token, self.exp, self.calls, self.closed = url, token, exp, [], False

    def call_tool(self, name, args=None, idempotent=False):
        self.calls.append((name, dict(args or {}), idempotent))
        return {"ok": True}

    def close(self):
        self.closed = True


def door():
    made = []
    d = MarketDoor(lambda u, t, e: made.append(FakeClient(u, t, e)) or made[-1])
    return d, made


def start(run_id="run-1", world=WORLD):
    return {"brief": "b", "client_name": "c", "goal": {"measure": "m", "text": "g"}, "run_id": run_id, "virtual_now": "t", "world": world}


# ------------------------------------------------------------ door
def test_the_token_is_found_under_the_known_key_or_a_single_other_token_key_and_never_guessed():
    assert extract_door(WORLD) == (WORLD["mcp_url"], TOKEN, WORLD["expires_at"])
    assert extract_door({"mcp_url": "https://x", "bearer": "nope"}) is None
    assert extract_door({"mcp_url": "https://x", "a_token": "t1", "b_token": "t2"}) is None          # two candidates: refuse to pick
    assert extract_door({"mcp_url": "https://x", "my_token": "t1"})[1] == "t1"
    assert extract_door({"operator_token": "t"}) is None and extract_door("x") is None


def test_a_write_gets_a_deterministic_idempotency_key_and_a_read_does_not():
    d, made = door(); assert d.open("run-1", WORLD)
    d.call("crm_upsert_lead", {"email": "a@x.test"}); d.call("crm_upsert_lead", {"email": "a@x.test"}); d.call("crm_upsert_lead", {"email": "b@x.test"}); d.call("crm_list_leads", {})
    c = made[0].calls
    assert c[0][1]["idempotency_key"] == c[1][1]["idempotency_key"] != c[2][1]["idempotency_key"] and c[0][1]["idempotency_key"] == idempotency_key("run-1", "crm_upsert_lead", {"email": "a@x.test"})
    assert "idempotency_key" not in c[3][1] and c[3][2] is True and c[0][2] is False                       # reads may be retried, writes may not
    d.call("calendar_book_call", {"idempotency_key": "mine", "slot": "s"}); assert made[0].calls[-1][1]["idempotency_key"] == "mine"


def test_a_tool_outside_the_brief_is_refused_and_nothing_is_sent():
    d, made = door(); d.open("run-1", WORLD)
    with pytest.raises(DoorError):
        d.call("delete_everything", {})
    assert made[0].calls == []


def test_a_closed_door_refuses_everything_and_close_drops_the_client():
    d, made = door()
    with pytest.raises(DoorError):
        d.call("policy_list", {})
    d.open("run-1", WORLD); d.close()
    assert made[0].closed and not d.is_open
    with pytest.raises(DoorError):
        d.call("crm_record_opt_out", {})


def test_a_world_without_a_token_leaves_the_door_closed_and_a_new_session_replaces_the_old_door():
    d, made = door()
    assert d.open("run-1", {"mcp_url": "https://x"}) is False and not made
    d.open("run-1", WORLD); d.open("run-2", dict(WORLD, operator_token="T2"))
    assert made[0].closed and made[1].token == "T2" and d.run_id == "run-2"


def test_the_status_and_errors_never_carry_the_token():
    d, _ = door(); d.open("run-1", WORLD)
    assert TOKEN not in json.dumps(d.status())
    try:
        d.call("nope")
    except DoorError as e:
        assert TOKEN not in str(e)


# ------------------------------------------------------------ translation
def test_mail_and_chat_become_a_customer_reply_only_when_they_carry_a_prospect_and_a_text():
    t = translate("mail.received", {"lead_id": "L1", "body": "Interested, call me"}, "e1")
    assert t.operator_kind == "customer_reply" and t.payload["prospect_id"] == "L1" and t.payload["text"] == "Interested, call me" and t.payload["external_id"] == "market:e1"
    assert translate("chat.message", {"prospect_id": "P", "text": "hi"}, "e2").operator_kind == "customer_reply"
    for bad in ({}, {"text": "no id"}, {"lead_id": "L"}, {"lead_id": "L", "body": "  "}, None):
        u = translate("mail.received", bad, "e3")
        assert u.operator_kind is None and "needs a prospect id" in u.reason


def test_owner_changed_marks_a_policy_change_that_needs_the_world_to_be_re_read_and_tick_is_a_heartbeat_marker():
    o = translate("owner.changed", {"anything": 1}, "e4")
    assert o.operator_kind == "policy_change" and o.needs_owner_refresh is True
    assert translate("tick", {}, "e5").operator_kind == "heartbeat" and translate("tick", None, "e5").needs_owner_refresh is False
    assert translate("deal.closed", {}, "e6").operator_kind is None


# ------------------------------------------------------------ session wiring
def record(s, event_id):
    return json.loads(s.db.one("SELECT result FROM op_operations WHERE idem_key LIKE ?", (f"delivery:%:{event_id}",))[0])


def test_start_opens_the_door_without_storing_the_token_and_stop_closes_it():
    s = new_system(); d, made = door(); m = MarketSession(s, d, background_discovery=False, background_operator=False)
    m.start_session(start())
    assert d.is_open and m.details()["world_door"] == "open"
    assert TOKEN not in json.dumps(s.db.all("SELECT request, result FROM op_operations")) and TOKEN not in json.dumps(s.db.all("SELECT detail FROM op_audit"))
    m.stop({"stop_id": "s1", "reason": "end", "virtual_now": "t"})
    assert made[0].closed and m.details()["world_door"] == "closed"
    m.stop({"stop_id": "s1", "reason": "end", "virtual_now": "t"})                       # a repeat is still safe
    with pytest.raises(DoorError):
        d.call("teamchat_post", {})


def test_deliver_translates_market_kinds_into_operator_events_and_records_why_when_it_cannot():
    s = new_system(); m = MarketSession(s, door()[0], background_discovery=False, background_operator=False); m.start_session(start(world={"mcp_url": "https://x"}))      # no token: closed door, the Operator's own bus
    m.deliver({"event_id": "e1", "kind": "mail.received", "payload": {"lead_id": "p1", "body": "hello"}, "virtual_now": "t"})
    assert record(s, "e1")["routed"] is True and record(s, "e1")["operator_kind"] == "customer_reply" and s.db.one("SELECT kind FROM op_events WHERE event_id='market:run-1:e1'")[0] == "customer_reply"
    m.deliver({"event_id": "e2", "kind": "mail.received", "payload": {"subject": "?"}, "virtual_now": "t"})
    r = record(s, "e2"); assert r["routed"] is False and "needs a prospect id" in r["untranslated_reason"] and s.db.one("SELECT COUNT(*) FROM op_events WHERE event_id='market:run-1:e2'")[0] == 0
    m.deliver({"event_id": "e3", "kind": "owner.changed", "payload": {"rule": "x"}, "virtual_now": "t"})
    assert record(s, "e3")["owner_refresh_pending"] is True and record(s, "e3")["operator_kind"] == "policy_change"
    m.deliver({"event_id": "e4", "kind": "tick", "payload": {}, "virtual_now": "t"})
    assert record(s, "e4")["operator_kind"] == "heartbeat"


def test_ask_person_gets_a_longer_read_timeout_only_when_the_client_accepts_one_and_other_tools_keep_the_default():
    seen = []

    class Slow:
        def call_tool(self, name, args=None, *, read_timeout=None, idempotent=False):
            seen.append((name, read_timeout)); return {"ok": True}

    d = MarketDoor(lambda u, t, e: Slow()); d.open("run-1", WORLD)
    d.call("ask_person", {"persona_id": "p_owner", "question": "q"}); d.call("crm_list_leads", {})
    assert seen == [("ask_person", 90.0), ("crm_list_leads", None)]
    d2, made = door(); d2.open("run-1", WORLD)                                    # a client without the argument is still called
    d2.call("ask_person", {"persona_id": "p_owner", "question": "q"})
    assert made[0].calls[0][0] == "ask_person"


def test_a_caller_that_bounds_a_read_gets_that_timeout_and_a_single_attempt_and_no_other_call_changes():
    seen = []

    class Recording:
        def call_tool(self, name, args=None, *, read_timeout=None, idempotent=False):
            seen.append((read_timeout, idempotent)); return {"ok": True}

        def close(self):
            pass
    door = MarketDoor(lambda u, t, e: Recording())
    door.open("run-1", {"mcp_url": "https://x", "operator_token": "T"})
    ask = {"persona_id": "p_owner", "question": "q"}
    door.call("ask_person", ask, read_timeout=45.0)
    door.call("ask_person", ask)
    assert seen == [(45.0, False), (90.0, True)]                             # idempotent=False: the client does not repeat an attempt that may have reached the world


def test_every_world_call_is_logged_with_its_duration_and_outcome_and_never_its_arguments(caplog):
    import logging
    d, _ = door(); d.open("run-1", WORLD)
    with caplog.at_level(logging.INFO, logger="operator_agent.market_door"):
        d.call("ask_person", {"persona_id": "p_owner", "question": "SECRET-QUESTION"})
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "tool=ask_person outcome=ok dur_ms=" in text and "SECRET-QUESTION" not in text and TOKEN not in text
