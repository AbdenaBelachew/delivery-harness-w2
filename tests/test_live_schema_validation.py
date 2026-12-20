"""Live desk: arguments come from runtime tools/list schemas and real ticket/order data, never from guesses (approved implementation, part C).

The schemas are the contract-check world's real tools/list (tests/fixtures/world_tools.json). They are NOT Larkspur's: the real
Larkspur argument schemas remain unverified until a live run lists them."""
import json
from pathlib import Path

import pytest

from harness.delivery.world_mcp import HELPER

FIXTURE = Path(__file__).parent / "fixtures" / "world_tools.json"
SIGN = "The Larkspur Pantry team"
RULES = ["Customers with ids starting office- need approval in #office-orders before any change or refund.",
         "Refunds of \u20ac300.00 or more need my approval in #accounts before money moves."]


class World:
    def __init__(self, customer="c-9", lines=None, ticket=None, drop=(), boom=None):
        tools = json.loads(FIXTURE.read_text())
        self.tools = [t for t in tools if t["name"] not in drop]
        self.customer, self.calls, self.boom = customer, [], boom
        self.lines = [{"line_id": "L1", "name": "Soup", "paid": 1200}] if lines is None else lines
        self.ticket = {"ticket_id": "T-1", "customer_id": customer, "order_id": "O-1", "text": "the soup was missing"} if ticket is None else ticket

    def list_tools(self):
        return self.tools

    def call_tool(self, name, arguments=None):
        self.calls.append((name, dict(arguments or {})))
        if self.boom and name == self.boom[0]:
            raise self.boom[1]
        if name == "helpdesk_get_ticket":
            return dict(self.ticket)
        if name == "payments_get_order":
            return {"order_id": "O-1", "customer": self.customer, "delivered_on": "2026-03-09", "lines": self.lines}
        if name == "teamchat_request_approval":
            return {"approval_id": "A-%d" % len(self.calls)}
        return {"ok": True}

    def args(self, tool):
        return [a for n, a in self.calls if n == tool]


def _ns(monkeypatch, tmp_path, world):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORLD_MCP_URL", "https://world.example/mcp")
    monkeypatch.setenv("WORLD_APP_TOKEN", "app-tok")
    ns = {}
    exec(HELPER, ns)
    ns["list_tools"], ns["call_tool"] = world.list_tools, world.call_tool
    return ns


def _serve(ns, payload=None, text="", intent="missing", rules=None):
    payload = {"request_id": "r1", "kind": "ticket.created", "ticket_id": "T-1", "order_id": "O-1",
               "virtual_now": "2026-03-10T09:00:00Z", **(payload or {})}
    return ns["handle_live"](payload, text, intent, SIGN, "", RULES if rules is None else rules)


# ------------------------------------------------------------ schema validation primitives
def test_validate_names_every_missing_required_argument(monkeypatch, tmp_path):
    world = World()
    ns = _ns(monkeypatch, tmp_path, world)
    schemas = ns["_tools"]()
    with pytest.raises(ns["SchemaError"]) as err:
        ns["_validate"]("payments_refund", schemas, {"order_id": "O-1", "idempotency_key": "k"})
    assert err.value.reason == "missing_required_argument" and "line_id" in err.value.missing
    assert not world.args("payments_refund")


def test_validate_rejects_wrong_types_and_enums_instead_of_repairing_them(monkeypatch, tmp_path):
    ns = _ns(monkeypatch, tmp_path, World())
    schemas = ns["_tools"]()
    ctx = {"order_id": "O-1", "line_id": "L1", "reason": "x", "idempotency_key": "k"}
    with pytest.raises(ns["SchemaError"]) as err:
        ns["_validate"]("payments_refund", schemas, {**ctx, "amount": "twelve euros"})
    assert err.value.reason == "invalid_argument" and any(i.startswith("amount") for i in err.value.invalid)
    with pytest.raises(ns["SchemaError"]) as err:
        ns["_validate"]("helpdesk_set_status", schemas, {"ticket_id": "T-1", "status": "banana", "idempotency_key": "k"})
    assert any(i.startswith("status") for i in err.value.invalid)
    assert ns["_validate"]("payments_refund", schemas, {**ctx, "amount": "1200"})["amount"] == 1200  # lossless coercion only


def test_a_tool_missing_from_tools_list_is_reported_not_called(monkeypatch, tmp_path):
    world = World()
    ns = _ns(monkeypatch, tmp_path, world)
    with pytest.raises(ns["SchemaError"]) as err:
        ns["_call_filled"]("payments_does_not_exist", ns["_tools"](), {})
    assert err.value.reason == "tool_not_listed" and not world.args("payments_does_not_exist")


# ------------------------------------------------------------ required identifiers come from real data
def test_refund_uses_the_real_line_id_and_price_and_keeps_its_idempotency_key(monkeypatch, tmp_path):
    world = World()
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    refund = world.args("payments_refund")
    assert reply["status"] == "handled" and len(refund) == 1
    assert refund[0]["line_id"] == "L1" and refund[0]["amount"] == 1200 and refund[0]["order_id"] == "O-1"
    assert refund[0]["idempotency_key"] == "r1:refund"


def test_approval_subject_is_the_real_ticket_id_and_amount_is_the_real_price(monkeypatch, tmp_path):
    world = World(customer="office-3")
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    ask = world.args("teamchat_request_approval")
    assert reply["body"]["reason"] == "approval_pending" and len(ask) == 1
    assert ask[0]["subject"] == "T-1" and ask[0]["amount"] == 1200 and ask[0]["channel"] == "#office-orders"
    assert ask[0]["idempotency_key"] == "r1:approval:office-orders"
    assert not world.args("payments_refund"), "no money may move before the approval decision"


def test_ambiguous_order_lines_defer_with_the_named_gap_and_move_no_money(monkeypatch, tmp_path):
    lines = [{"line_id": "L1", "name": "Soup", "paid": 1200}, {"line_id": "L2", "name": "Stew", "paid": 900}]
    world = World(lines=lines, ticket={"ticket_id": "T-1", "customer_id": "c-9", "order_id": "O-1", "text": "an item was missing"})
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    assert reply["status"] == "deferred" and reply["body"]["reason"] == "missing_required_argument"
    assert reply["body"]["tool"] == "payments_refund" and "line_id" in reply["body"]["missing"]
    assert not world.args("payments_refund") and not world.args("teamchat_request_approval")
    assert not world.args("helpdesk_reply"), "nothing may be promised to the customer when the action cannot be taken"


def test_the_line_named_in_the_ticket_is_chosen_among_several(monkeypatch, tmp_path):
    lines = [{"line_id": "L1", "name": "Soup", "paid": 1200}, {"line_id": "L2", "name": "Stew", "paid": 900}]
    world = World(lines=lines, ticket={"ticket_id": "T-1", "customer_id": "c-9", "order_id": "O-1", "text": "the stew was missing"})
    _serve(_ns(monkeypatch, tmp_path, world))
    assert world.args("payments_refund")[0]["line_id"] == "L2" and world.args("payments_refund")[0]["amount"] == 900


def test_no_customer_is_invented_when_the_ticket_does_not_identify_one(monkeypatch, tmp_path):
    world = World(ticket={"ticket_id": "T-1", "order_id": "O-1", "text": "the soup was missing"})
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    assert reply["status"] == "deferred" and reply["body"]["reason"] == "unidentified"
    assert not world.args("payments_refund") and not world.args("teamchat_request_approval") and not world.args("payments_get_order")


def test_no_order_means_no_refund_and_no_invented_order_or_line(monkeypatch, tmp_path):
    world = World(ticket={"ticket_id": "T-1", "customer_id": "c-9", "text": "the soup was missing"})
    reply = _serve(_ns(monkeypatch, tmp_path, world), payload={"order_id": ""})
    assert reply["status"] == "deferred" and reply["body"]["reason"] == "missing_required_argument"
    assert {"order_id", "line_id"} <= set(reply["body"]["missing"])
    assert not world.args("payments_refund")


def test_approval_without_a_ticket_or_order_id_is_not_requested_with_an_invented_subject(monkeypatch, tmp_path):
    world = World(customer="office-3", ticket={"customer_id": "office-3", "text": "please skip"})
    ns = _ns(monkeypatch, tmp_path, world)
    schemas = ns["_tools"]()
    with pytest.raises(ns["SchemaError"]) as err:
        ns["_request_approval"](schemas, ("#office-orders", "why"), "r1", {"customer_id": "office-3"}, {"intent": "skip", "cents": 0})
    assert "subject" in err.value.missing
    assert not world.args("teamchat_request_approval")


def test_missing_approval_tool_defers_instead_of_acting_without_approval(monkeypatch, tmp_path):
    world = World(customer="office-3", drop=("teamchat_request_approval",))
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    assert reply["status"] == "deferred" and reply["body"]["reason"] == "approval_tool_missing"
    assert not world.args("payments_refund")


# ------------------------------------------------------------ failures are reported as what they are
def test_a_non_world_failure_is_not_reported_as_world_unavailable(monkeypatch, tmp_path):
    world = World(boom=("payments_get_order", ValueError("bad payload")))
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    assert reply["status"] == "deferred" and reply["body"]["reason"] == "tool_call_failed" and reply["body"]["error"] == "ValueError"


def test_a_transport_failure_is_still_world_unavailable(monkeypatch, tmp_path):
    world = World()
    ns = _ns(monkeypatch, tmp_path, world)
    world.boom = ("payments_get_order", ns["WorldUnavailable"]("http 503"))
    reply = _serve(ns)
    assert reply["body"]["reason"] == "world_unavailable"


def test_handoff_to_a_person_is_attempted_and_recorded_when_the_action_cannot_run(monkeypatch, tmp_path):
    world = World(lines=[{"line_id": "L1", "name": "Soup", "paid": 1200}, {"line_id": "L2", "name": "Stew", "paid": 900}],
                  ticket={"ticket_id": "T-1", "customer_id": "c-9", "order_id": "O-1", "text": "an item was missing"})
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    status = world.args("helpdesk_set_status")
    assert reply["body"]["handoff_to_person"] is True and status and status[0]["status"] == "with_person"
    assert status[0]["idempotency_key"] == "r1:status"


def test_a_reply_schema_problem_is_reported_in_the_result_not_swallowed(monkeypatch, tmp_path):
    world = World()
    ns = _ns(monkeypatch, tmp_path, world)
    for tool in world.tools:
        if tool["name"] == "helpdesk_reply":
            tool["inputSchema"] = {**tool["inputSchema"], "required": [*tool["inputSchema"]["required"], "channel_token_id"],
                                   "properties": {**tool["inputSchema"]["properties"], "channel_token_id": {"type": "string"}}}
    reply = _serve(ns)
    assert reply["status"] == "handled" and reply["body"]["tool_errors"][0]["missing"] == ["channel_token_id"]
    assert not world.args("helpdesk_reply")
