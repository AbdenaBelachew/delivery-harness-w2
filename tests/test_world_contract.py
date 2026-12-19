import json
from pathlib import Path

import httpx
import pytest

from harness.product import builtin
from harness.world.client import McpWorld
from harness.world.contract import REQUIRED_FACTORY_TOOLS, check_tools, validate_args

TOOLS = json.loads((Path(__file__).parent / "fixtures" / "world_tools.json").read_text())
TOOLS = TOOLS if isinstance(TOOLS, list) else TOOLS["tools"]
BY = {t["name"]: t for t in TOOLS}
FACTORY, APP = "factory-tok-AAAA", "app-tok-BBBB"


def server(calls, headers_seen):
    def h(req):
        body = json.loads(req.content or b"{}"); headers_seen.append(req.headers.get("authorization"))
        m, rid = body.get("method"), body.get("id")
        if m == "notifications/initialized": return httpx.Response(202)
        if m == "initialize": return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": {}})
        if m == "tools/list": return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        calls.append((body["params"]["name"], body["params"]["arguments"]))
        data = {"client": "Halden", "brief": "desk", "people": [{"id": "rosa", "name": "Rosa", "role": "ops"}]} if body["params"]["name"] == "view" else {"reply": "ok"}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": {"structuredContent": {"ok": True, "data": data}}})
    return httpx.MockTransport(h)


def world(token=FACTORY):
    calls, hs = [], []
    return McpWorld("http://w/mcp", token, client=httpx.Client(transport=server(calls, hs)), sleep=lambda s: None), calls, hs


def test_real_tool_names_present_and_old_doc_names_absent():
    assert check_tools(TOOLS) == []
    assert not {"world_brief", "world_ask", "world_clock"} & set(BY)        # these names are not in the real world
    assert check_tools([{"name": "view"}]) == [f"required tool missing: {n}" for n in REQUIRED_FACTORY_TOOLS if n != "view"]


def test_dynamic_discovery_via_tools_list():
    w, _, _ = world(); assert w.verify_tools() == []


def test_every_call_the_client_makes_validates_against_published_schemas():
    w, calls, _ = world()
    w.brief("o1"); w.ask("o1", "rosa", "What is the return window?")
    w.mark_build_complete("o1", {"version": "1.0.0", "product_id": "p"})
    w.report_change_live("o1", "p", "2.0.0", "abc1234"); w.report_change_live("o1", "p", "2.0.0", "")
    w.report_change_live("o1", "p", "2.0.0", "abc1234", {"health": "https://h.example/healthz"})
    w.practice_reset()
    assert [c[0] for c in calls] == ["view", "ask_person", "mark_build_complete", "report_change_live", "report_change_live", "report_change_live", "practice_reset"]
    assert calls[5][1]["endpoints"] == {"health": "https://h.example/healthz"}
    for name, args in calls:
        assert validate_args(BY[name], args) == [], (name, args)


def test_validator_catches_wrong_names_and_values():
    assert validate_args(BY["ask_person"], {"person_id": "rosa", "question": "q"})                   # wrong field name
    assert validate_args(BY["ask_person"], {"persona_id": "Rosa!", "question": "q"})                 # pattern
    assert validate_args(BY["ask_person"], {"persona_id": "rosa", "question": "x" * 501})            # maxLength
    assert validate_args(BY["report_change_live"], {"order_id": "o1"})                               # version missing


def test_factory_world_sends_only_the_factory_token_and_app_world_only_the_app_token(monkeypatch):
    made = []
    class Rec:
        def __init__(self, url, token, **kw): made.append(token)
    monkeypatch.setattr(builtin, "McpWorld", Rec)
    wd = {"mcp_url": "http://w", "factory_token": FACTORY, "app_token": APP}
    builtin.factory_world(wd); builtin.app_world(wd)
    assert made == [FACTORY, APP]


def test_app_world_never_falls_back_to_the_factory_token():
    with pytest.raises(ValueError) as e: builtin.app_world({"mcp_url": "http://w", "factory_token": FACTORY})
    assert FACTORY not in str(e.value)


def test_authorization_header_carries_exactly_the_given_token_and_errors_do_not_leak_it():
    w, _, hs = world(APP); w.view()
    assert set(hs) == {f"Bearer {APP}"}
    bad = McpWorld("http://w/mcp", FACTORY, client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401))), sleep=lambda s: None)
    with pytest.raises(Exception) as e: bad.view()
    assert FACTORY not in str(e.value)


def test_no_retry_on_authorization_failure_and_bounded_retry_on_503():
    n = {"c": 0}
    def h(req):
        n["c"] += 1; return httpx.Response(401)
    w = McpWorld("http://w/mcp", FACTORY, client=httpx.Client(transport=httpx.MockTransport(h)), sleep=lambda s: None)
    with pytest.raises(Exception): w.view()
    assert n["c"] == 1
    n["c"] = 0
    w2 = McpWorld("http://w/mcp", FACTORY, retries=3, client=httpx.Client(transport=httpx.MockTransport(lambda r: (n.__setitem__("c", n["c"] + 1), httpx.Response(503))[1])), sleep=lambda s: None)
    with pytest.raises(Exception): w2.view()
    assert n["c"] == 3
