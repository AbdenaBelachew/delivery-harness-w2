"""Step 3a, LOCAL: read-only discovery of the world's tools and Owner Brief. Proves what is captured, that only reads are made, that failures are recorded and not raised, that the token never lands in storage,
and that stop prevents any later discovery. The world's real tool list and brief shape are UNVERIFIED until a real run."""
import json

from fastapi.testclient import TestClient

from operator_agent import relay as relay_mod
from operator_agent.api.app import Settings, create_app
from operator_agent.db import OpDb
from operator_agent.evals.cases import new_system
from operator_agent.integrations.market_door import MarketDoor, READ_TOOLS
from operator_agent.services.market_session import MarketSession
from operator_agent.services.world_discovery import capture, latest, summary

TOKEN = "WORLD-DOOR-TOKEN-MUST-NOT-LEAK"
WORLD = {"mcp_url": "https://sim.example.test/mcp/run-1", "operator_token": TOKEN}
TOOLS = [{"name": "crm_upsert_lead", "description": "d", "inputSchema": {"type": "object", "properties": {"email": {}, "idempotency_key": {}}}}, {"name": "policy_list", "description": "owner brief"}]
BRIEF = {"pages": [{"id": "owner-brief", "title": "Owner Brief"}, {"id": "written-rules", "title": "Rules"}], "policies": [{"id": "p1", "title": "No discounts over 10%"}], "api_key": "should-be-removed"}
PAGES = {"owner-brief": {"id": "owner-brief", "text": "Sell Product A pilots."}, "written-rules": {"id": "written-rules", "text": "R1 never contact an opted-out person."}}


class Fake:
    def __init__(self, url, token, exp, *, fail=False):
        self.calls, self.fail, self.closed = [], fail, False

    def list_tools(self):
        if self.fail:
            raise RuntimeError("tools/list boom")
        return TOOLS

    def call_tool(self, name, args=None, idempotent=False):
        self.calls.append((name, idempotent, args))
        if self.fail:
            raise RuntimeError("policy_list boom")
        if name == "policy_read":
            return PAGES[args["page_id"]]
        return BRIEF

    def close(self):
        self.closed = True


def make(fail=False):
    made = []
    d = MarketDoor(lambda u, t, e: made.append(Fake(u, t, e, fail=fail)) or made[-1])
    return d, made


def start(run_id="run-1"):
    return {"brief": "b", "client_name": "c", "goal": {"measure": "m", "text": "g"}, "run_id": run_id, "virtual_now": "t", "world": WORLD}


def test_capture_stores_tool_schemas_and_the_brief_and_makes_only_reads():
    s = new_system(); d, made = make(); d.open("run-1", WORLD)
    r = capture(d, s.db, "run-1", "session_start")
    assert r["state"] == "captured" and r["tool_names"] == ["crm_upsert_lead", "policy_list"] and r["owner_brief"]["policies"][0]["id"] == "p1" and r["owner_pages"] == PAGES
    assert "idempotency_key" in json.dumps(r["tools"])                                  # schema argument names are kept: they are what the writing adapters need
    assert "api_key" not in json.dumps(r["owner_brief"]) and TOKEN not in json.dumps(s.db.all("SELECT request, result FROM op_operations"))
    assert [c[0] for c in made[0].calls] == ["policy_list", "policy_read", "policy_read", "view", "world_channel_list", "crm_list_leads", "calendar_list_bookings"] and [c[2] for c in made[0].calls[1:3]] == [{"page_id": "owner-brief"}, {"page_id": "written-rules"}] and sorted(r["world_state"]) == ["calendar_list_bookings", "crm_list_leads", "view", "world_channel_list"] and all(c[1] is True for c in made[0].calls) and "policy_list" in READ_TOOLS


def test_capture_is_idempotent_once_captured_and_retries_after_a_failure():
    s = new_system(); d, made = make(fail=True); d.open("run-1", WORLD)
    bad = capture(d, s.db, "run-1", "session_start")
    assert bad["state"] == "failed" and len(bad["errors"]) == 6 and TOKEN not in json.dumps(bad)
    d2, _ = make(); d2.open("run-1", WORLD)
    good = capture(d2, s.db, "run-1", "session_start")
    assert good["state"] == "captured" and s.db.one("SELECT COUNT(*) FROM op_operations WHERE kind='world_discovery'")[0] == 1
    again = capture(d2, s.db, "run-1", "session_start")
    assert again == good and s.db.one("SELECT COUNT(*) FROM op_operations WHERE kind='world_discovery'")[0] == 1


def test_a_closed_door_is_a_recorded_failure_not_an_exception():
    s = new_system(); d, _ = make()
    assert capture(d, s.db, "run-1", "x")["state"] == "failed" and summary(s.db)["state"] == "failed"


def test_start_session_captures_in_the_background_path_and_status_reports_it():
    s = new_system(); d, made = make(); m = MarketSession(s, d, background_discovery=False, background_operator=False)
    assert summary(s.db) == {"state": "none"}
    m.start_session(start())
    st = m.details()["world_discovery"]
    assert st == {"state": "captured", "reason": "session_start", "tools": 2, "owner_brief": True, "pages": 2, "errors": 0}


def test_a_session_without_a_token_makes_no_discovery_and_owner_changed_re_reads_the_brief_once():
    s = new_system(); d, made = make(); m = MarketSession(s, d, background_discovery=False, background_operator=False)
    m.start_session(dict(start("run-0"), world={"mcp_url": "https://x"}))
    assert latest(s.db) is None
    m.start_session(start("run-1"))
    m.deliver({"event_id": "e1", "kind": "owner.changed", "payload": {}, "virtual_now": "t"}); m.deliver({"event_id": "e1", "kind": "owner.changed", "payload": {}, "virtual_now": "t"})
    n = s.db.one("SELECT COUNT(*) FROM op_operations WHERE kind='world_discovery'")[0]
    assert n == 2 and latest(s.db)["reason"] == "owner_changed:e1"                       # the repeat of e1 did not capture again


def test_after_stop_no_discovery_happens():
    s = new_system(); d, made = make(); m = MarketSession(s, d, background_discovery=False, background_operator=False)
    m.start_session(start()); m.stop({"stop_id": "s1", "reason": "end", "virtual_now": "t"})
    before = len(made[0].calls)
    m.deliver({"event_id": "e9", "kind": "owner.changed", "payload": {}, "virtual_now": "t"})
    assert len(made[0].calls) == before and latest(s.db)["reason"] == "session_start"


def test_the_admin_endpoint_returns_the_latest_snapshot_and_needs_the_admin_token(monkeypatch):
    s = new_system(); d, _ = make(); d.open("run-1", WORLD); capture(d, s.db, "run-1", "session_start")
    app = create_app(Settings(admin_token="adm", model_provider="scripted"), db=s.db)
    with TestClient(app) as http:
        assert http.get("/admin/world-discovery").status_code in (401, 403)
        j = http.get("/admin/world-discovery", headers={"Authorization": "Bearer adm"}).json()
    assert j["state"] == "captured" and j["tool_names"] == ["crm_upsert_lead", "policy_list"] and TOKEN not in json.dumps(j)


def test_a_page_that_cannot_be_read_is_an_error_entry_and_the_other_pages_are_still_captured():
    s = new_system(); d, made = make(); d.open("run-1", WORLD)
    orig = made[0].call_tool
    def flaky(name, args=None, idempotent=False):
        if name == "policy_read" and args["page_id"] == "owner-brief":
            raise RuntimeError("page boom")
        return orig(name, args, idempotent)
    made[0].call_tool = flaky
    r = capture(d, s.db, "run-1", "session_start")
    assert r["state"] == "captured" and list(r["owner_pages"]) == ["written-rules"] and any("owner-brief" in e for e in r["errors"])
