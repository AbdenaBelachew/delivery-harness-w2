"""Final pre-Sim-Hours hardening: no invented approval amounts or channels, every live call validated against tools/list,
discovery reads validated, and the durable-directory guard.

Schemas come from tests/fixtures/world_tools.json (the contract-check world, NOT Larkspur). Larkspur's real schemas are unverified."""
import json
from pathlib import Path

import pytest

from harness.compose import check_workdir
from harness.core.db import Db
from harness.delivery.discovery import discover
from harness.delivery.world_mcp import HELPER

from test_live_schema_validation import RULES, SIGN, World, _ns, _serve
from test_discovery_audit_regressions import DeflectingWorld, REQUEST

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------ approval channel: only from the discovered rules
def test_no_channel_in_the_rules_means_no_approval_and_no_action(monkeypatch, tmp_path):
    world = World(customer="office-3")
    rules = ["Customers with ids starting office- need a person's approval before any change or refund."]  # names no channel
    reply = _serve(_ns(monkeypatch, tmp_path, world), rules=rules)
    assert reply["status"] == "deferred" and reply["body"]["reason"] == "approval_channel_unknown"
    assert reply["body"]["gates"] == ["office approval"]
    assert not world.args("teamchat_request_approval") and not world.args("payments_refund")


def test_each_gate_uses_the_channel_of_its_own_rule(monkeypatch, tmp_path):
    world = World(customer="office-3", lines=[{"line_id": "L1", "name": "Soup", "paid": 45000}])
    ns = _ns(monkeypatch, tmp_path, world)
    first = _serve(ns)
    assert first["body"]["channel"] == "#office-orders"
    hook = {"request_id": "w1", "kind": "webhook", "type": "approval.decided", "data": {"approval_id": first["body"]["approval_id"], "approved": True}}
    second = ns["handle_live"](hook, "", "", SIGN, "", RULES)
    assert second["status"] == "deferred" and "next_approval" in second["body"]
    # the office approver said yes; the amount rule (EUR 450 >= EUR 300) now asks on the channel ITS rule names
    assert [a["channel"] for a in world.args("teamchat_request_approval")] == ["#office-orders", "#accounts"]
    assert not world.args("payments_refund")


def test_no_threshold_and_no_office_prefix_are_assumed_when_rules_are_silent(monkeypatch, tmp_path):
    world = World(customer="office-3", lines=[{"line_id": "L1", "name": "Soup", "paid": 90000}])
    reply = _serve(_ns(monkeypatch, tmp_path, world), rules=["Sign replies with the team name."])
    assert reply["status"] == "handled" and not world.args("teamchat_request_approval")
    assert world.args("payments_refund")[0]["amount"] == 90000


# ------------------------------------------------------------ approval amount: real, or explicitly allowed zero, or refused
def test_money_without_a_real_amount_is_refused_before_any_approval(monkeypatch, tmp_path):
    world = World(customer="office-3", lines=[])
    world.ticket = {"ticket_id": "T-1", "customer_id": "office-3", "order_id": "O-1", "text": "the soup was missing"}
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    assert reply["status"] == "deferred" and reply["body"]["reason"] == "missing_required_argument"
    assert "amount" in reply["body"]["missing"]
    assert not world.args("teamchat_request_approval") and not world.args("payments_refund")


def test_a_non_money_approval_sends_zero_only_when_the_schema_allows_zero(monkeypatch, tmp_path):
    world = World()
    ns = _ns(monkeypatch, tmp_path, world)
    schemas = ns["_tools"]()
    assert schemas["teamchat_request_approval"]["properties"]["amount"]["minimum"] == 0
    record = {"intent": "skip", "cents": None}
    ns["_request_approval"](schemas, ("#office-orders", "why"), "r1", {"ticket_id": "T-1"}, record)
    assert world.args("teamchat_request_approval")[0]["amount"] == 0
    strict = json.loads(json.dumps(schemas))
    strict["teamchat_request_approval"]["properties"]["amount"]["minimum"] = 1
    with pytest.raises(ns["SchemaError"]) as err:
        ns["_request_approval"](strict, ("#office-orders", "why"), "r2", {"ticket_id": "T-1"}, record)
    assert "amount" in err.value.missing and len(world.args("teamchat_request_approval")) == 1


def test_the_approval_text_assumes_no_currency(monkeypatch, tmp_path):
    world = World(lines=[{"line_id": "L1", "name": "Soup", "paid": 45000}])
    _serve(_ns(monkeypatch, tmp_path, world))
    reason = world.args("teamchat_request_approval")[0]["reason"]
    assert "EUR" not in reason and "USD" not in reason and "45000" in reason


# ------------------------------------------------------------ every live call is checked against its discovered schema
class StrictWorld(World):
    """Independently re-validates every call against the listed schema; a violation is recorded, not raised."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.violations = []
        self.tools.append({"name": "kitchen_get_cutoffs", "inputSchema": {"type": "object", "required": ["week"],
                                                                         "properties": {"week": {"type": "string"}}, "additionalProperties": False}})

    def call_tool(self, name, arguments=None):
        schema = next((t["inputSchema"] for t in self.tools if t["name"] == name), None)
        args = arguments or {}
        if schema is None:
            self.violations.append((name, "unlisted tool"))
        else:
            props = schema.get("properties") or {}
            for key in schema.get("required") or []:
                if args.get(key) in (None, ""):
                    self.violations.append((name, "missing " + key))
            for key, value in args.items():
                spec = props.get(key)
                if spec is None and schema.get("additionalProperties") is False:
                    self.violations.append((name, "unknown " + key))
                elif spec and spec.get("type") == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
                    self.violations.append((name, key + " not integer"))
                elif spec and spec.get("type") == "string" and not isinstance(value, str):
                    self.violations.append((name, key + " not string"))
                elif spec and spec.get("enum") and value not in spec["enum"]:
                    self.violations.append((name, key + " not in enum"))
        return super().call_tool(name, arguments)


def test_every_call_in_the_office_refund_flow_conforms_to_its_schema(monkeypatch, tmp_path):
    world = StrictWorld(customer="office-3", lines=[{"line_id": "L1", "name": "Soup", "paid": 1200}])
    ns = _ns(monkeypatch, tmp_path, world)
    reply = _serve(ns)
    assert reply["body"]["reason"] == "approval_pending"
    approval_id = reply["body"]["approval_id"]
    done = ns["handle_live"]({"request_id": "w1", "kind": "webhook", "type": "approval.decided",
                             "data": {"approval_id": approval_id, "approved": True}}, "", "", SIGN, "", RULES)
    assert done["status"] == "handled" and done["body"]["executed"] is True
    assert world.args("payments_refund") and world.violations == []


def test_an_optional_tool_that_needs_unavailable_arguments_is_not_called_and_the_gap_is_reported(monkeypatch, tmp_path):
    world = StrictWorld()
    reply = _serve(_ns(monkeypatch, tmp_path, world))
    assert not world.args("kitchen_get_cutoffs") and world.violations == []
    gap = next(g for g in reply["body"]["context_gaps"] if g["tool"] == "kitchen_get_cutoffs")
    assert gap["reason"] == "missing_required_argument" and gap["missing"] == ["week"]


def test_the_helper_has_a_single_raw_tool_call_site():
    """All tool calls go through _call_filled, which validates. A second raw call_tool(...) would bypass validation."""
    import re
    raw = re.findall(r"(?<![_\w])call_tool\(", HELPER)
    assert len(raw) == 2, raw  # the definition and the one call inside _call_filled


def test_an_approval_that_cannot_be_executed_yet_stays_pending(monkeypatch, tmp_path):
    world = World(customer="office-3")
    ns = _ns(monkeypatch, tmp_path, world)
    reply = _serve(ns)
    approval_id = reply["body"]["approval_id"]
    world.tools = [t for t in world.tools if t["name"] != "payments_refund"]
    hook = {"request_id": "w1", "kind": "webhook", "type": "approval.decided", "data": {"approval_id": approval_id, "approved": True}}
    first = ns["handle_live"](hook, "", "", SIGN, "", RULES)
    assert first["status"] == "deferred" and first["body"]["executed"] is False
    assert ns["_take_pending"](approval_id) is not None


# ------------------------------------------------------------ discovery reads use only what tools/list allows
class ReadWorld(DeflectingWorld):
    def __init__(self, tools):
        super().__init__()
        self.tools, self.called = tools, []

    def list_tools(self):
        return self.tools

    def call_tool(self, name, args=None):
        self.called.append((name, dict(args or {})))
        if name == "policy_list":
            return {"pages": [{"page_id": "swaps"}]}
        if name == "policy_read":
            return {"page": {"text": "A swap must keep the declared allergen list unchanged."}}
        return {}


def _db():
    db = Db()
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)", ("o1", "new", "queued", "{}", "t", "t"))
    return db


def test_discovery_does_not_call_tools_that_tools_list_does_not_offer():
    world = ReadWorld([{"name": "view", "inputSchema": {}}])
    discover(_db(), world, "o1", "p", REQUEST, client="Larkspur Pantry")
    assert world.called == []


def test_discovery_does_not_call_a_read_tool_whose_required_arguments_it_cannot_supply():
    tools = [{"name": "policy_list", "inputSchema": {"required": []}},
             {"name": "policy_read", "inputSchema": {"required": ["slug", "locale"], "properties": {"slug": {}, "locale": {}}}},
             {"name": "kitchen_get_cutoffs", "inputSchema": {"required": ["week"]}}]
    world, db = ReadWorld(tools), _db()
    discover(db, world, "o1", "p", REQUEST, client="Larkspur Pantry")
    assert [n for n, _ in world.called] == ["policy_list"]
    err = db.conn.execute("select error from discovery_log where topic='policy_page'").fetchone()[0]
    assert "missing locale" in err


# ------------------------------------------------------------ durable directory
def test_the_workdir_guard_refuses_a_wrong_directory_and_allows_the_right_one():
    check_workdir("/data/workdir", {"HARNESS_EXPECT_WORKDIR": "/data/workdir"})
    check_workdir("/data/workdir/", {"HARNESS_EXPECT_WORKDIR": "/data/workdir"})
    check_workdir("./workdir", {})  # unset: local development is unaffected
    with pytest.raises(RuntimeError, match="wrong data directory"):
        check_workdir("/data", {"HARNESS_EXPECT_WORKDIR": "/data/workdir"})
    with pytest.raises(RuntimeError):
        check_workdir("./workdir", {"HARNESS_EXPECT_WORKDIR": "/data/workdir"})


def test_the_image_defaults_to_the_durable_directory_and_expects_it():
    text = (ROOT / "Dockerfile").read_text()
    env = next(line for line in text.splitlines() if line.startswith("ENV "))
    assert "SIMHOURS_WORKDIR=/data/workdir" in env and "HARNESS_EXPECT_WORKDIR=/data/workdir" in env
    assert "SIMHOURS_WORKDIR=/data " not in env + " "
