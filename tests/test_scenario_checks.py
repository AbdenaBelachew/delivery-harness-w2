"""World-backed scenario checks and runtime probes of the independent examiner.

They prove: the examiner's in-memory world validates calls against the scenario's own tool schemas and applies keyed writes once; the
scenario checks take every parameter from the active requirements' text (and make no check for a rule that is not stated); a defect in
the shipped runtime is caught by them (the verifier is not weakened); the model is asked only for what the harness cannot cover itself.
They do not prove the hidden scenario's rules or the shapes of its read results."""
import json
import re
import shutil
from pathlib import Path

import pytest

from harness.delivery.mold import Mold, Requirement
from harness.delivery.runtime import install
from harness.delivery.world_mcp import HELPER
from harness.verification import independent_examiner as ie
from harness.verification.scenarios import runtime_probes, scenario_checks
from harness.verification.world_stub import StubWorld

TOOLS = json.loads((Path(__file__).parent / "fixtures" / "larkspur_tools.json").read_text(encoding="utf-8"))
TABLE = '{"cutoffs": {"tue": "sun 18:00", "thu": "tue 18:00"}, "tz": "Europe/Dublin"}'


def req(rid, kind, text):
    return Requirement(rid, text, kind, evidence=("qa:1",))


def mold(*pairs):
    return Mold("p1", 1, tuple([req("REQ-ORDER", "order", "build a desk")] + [req(rid, kind, text) for rid, kind, text in pairs]))


FULL = mold(("A", "approval_requirements", "Office customers (customer ids starting office-) need my approval in #office-orders first."),
            ("B", "approval_requirements", "Refunds of \u20ac300.00 or more need my approval in #accounts before money moves."),
            ("C", "business_policies", "Never swap a meal into one that contains an allergen the subscription declares."),
            ("D", "financial_limits", "Missing items are refunded to the card at the meal's price. Spoiled items get store credit, and only with a photo."),
            ("E", "policy_page", TABLE),
            ("F", "customer_communication", "Sign replies 'The Larkspur Pantry team' and keep them short."))


def product(tmp_path, helper=HELPER, m=FULL):
    root = tmp_path / "prod"
    root.mkdir()
    install(root)
    (root / "world_mcp.py").write_text(helper, encoding="utf-8")
    (root / "mold.json").write_text(m.to_json(), encoding="utf-8")
    return root


def run(root, cases, **kw):
    work = Path(str(root) + "-copy")
    shutil.copytree(root, work, ignore=shutil.ignore_patterns("tests", ".sandbox-state"))
    return ie.run_suite(str(work), cases, 60, tools=TOOLS, **kw)


# ---------------------------------------------------------------- the in-memory world
def stub(fixture=None):
    return StubWorld(fixture or {"tickets": {"T-1": {"ticket_id": "T-1"}}}, TOOLS)


def call(w, name, args):
    return w.post({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]["structuredContent"]


def test_stub_rejects_a_call_that_breaks_the_scenario_schema():
    w = stub()
    assert call(w, "payments_refund", {"order_id": "O-1", "amount": "12.00", "reason": "x", "idempotency_key": "k"})["error"]["code"] == "invalid_arguments"
    assert call(w, "payments_refund", {"order_id": "O-1", "amount": 1200, "idempotency_key": "k"})["error"]["code"] == "invalid_arguments"   # reason missing
    assert call(w, "no_such_tool", {})["error"]["code"] == "unknown_tool"
    assert not w.writes


def test_stub_applies_a_keyed_write_once_and_reports_the_missing_entity():
    w = stub()
    args = {"order_id": "O-1", "amount": 1200, "reason": "missing", "idempotency_key": "r:refund"}
    call(w, "payments_refund", args)
    call(w, "payments_refund", args)
    assert len(w.take_writes()) == 1 and w.take_writes() == []
    assert call(w, "helpdesk_get_ticket", {"ticket_id": "T-404"})["error"]["code"] == "not_found"


# ---------------------------------------------------------------- parameters come from the requirements
def test_every_parameter_is_parsed_from_the_requirement_text():
    cases = {c["id"]: c for c in scenario_checks(FULL, TOOLS)}
    assert set(cases) == {"sc-office-approval", "sc-approval-threshold", "sc-allergen-swap", "sc-spoiled-photo", "sc-missing-refund", "sc-cutoff", "sc-signature"}
    office = cases["sc-office-approval"]
    assert office["world"]["tickets"]["T-1"]["customer_id"] == "office-77"
    assert office["steps"][0]["expect"]["wrote"][0]["args"] == {"channel": "#office-orders"}
    threshold = cases["sc-approval-threshold"]
    assert threshold["world"]["orders"]["O-1"]["lines"][0]["paid"] == 30000 and threshold["world"]["orders"]["O-2"]["lines"][0]["paid"] == 29999
    assert threshold["steps"][0]["expect"]["wrote"][0]["args"] == {"amount": 30000, "channel": "#accounts"}
    assert cases["sc-cutoff"]["world"]["cutoffs"]["cutoffs"]["thu"] == "tue 18:00"
    assert cases["sc-signature"]["steps"][0]["expect"]["wrote"][0]["args"] == {"text": "The Larkspur Pantry team"}
    assert cases["sc-cutoff"]["covers"] == ["E"] and cases["sc-allergen-swap"]["covers"] == ["C"]


def test_a_changed_rule_changes_the_check_and_an_unstated_rule_produces_none():
    other = mold(("A", "approval_requirements", "Refunds over \u20ac500 need my approval in #finance first."))
    cases = {c["id"]: c for c in scenario_checks(other, TOOLS)}
    assert set(cases) == {"sc-approval-threshold"}
    assert cases["sc-approval-threshold"]["world"]["orders"]["O-1"]["lines"][0]["paid"] == 50001
    assert cases["sc-approval-threshold"]["steps"][0]["expect"]["wrote"][0]["args"]["channel"] == "#finance"
    assert scenario_checks(mold(("A", "customer_communication", "Keep replies short and warm.")), TOOLS) == []


def test_a_superseded_requirement_is_not_covered_and_no_world_means_no_scenario_checks():
    old = Requirement("OLD", "Refunds of \u20ac300.00 or more need my approval in #accounts.", "approval_requirements", evidence=("qa:1",))
    new = Requirement("NEW", "Refunds of \u20ac500.00 or more need my approval in #accounts.", "approval_requirements", evidence=("qa:2",), supersedes=("OLD",))
    m = Mold("p1", 2, (old, new))
    only = scenario_checks(m, TOOLS)
    assert [c["covers"] for c in only] == [["NEW"]] and only[0]["world"]["orders"]["O-1"]["lines"][0]["paid"] == 50000
    assert scenario_checks(FULL, []) == [] and scenario_checks(FULL, [{"name": "orders_get"}]) == []


# ---------------------------------------------------------------- they pass on the shipped runtime and catch a defective one
def test_the_scenario_checks_and_probes_pass_against_the_shipped_runtime(tmp_path):
    cases = scenario_checks(FULL, TOOLS) + runtime_probes()
    results = run(product(tmp_path), cases)
    assert {k: v[1] for k, v in results.items() if not v[0]} == {}


@pytest.mark.parametrize("old,new,failing", [
    ("def _threshold_cents(rules, intent=None):", "def _threshold_cents(rules, intent=None):\n    return None", "sc-approval-threshold"),
    ("def _office_prefix(rules):", "def _office_prefix(rules):\n    return None", "sc-office-approval"),
    ("def _has_photo(*sources):", "def _has_photo(*sources):\n    return True", "sc-spoiled-photo"),
])
def test_a_defect_in_the_shipped_runtime_fails_the_matching_check(tmp_path, old, new, failing):
    assert HELPER.count(old) == 1
    results = run(product(tmp_path, HELPER.replace(old, new)), scenario_checks(FULL, TOOLS))
    assert results[failing][0] is False and results[failing][1]


def test_a_world_without_a_listed_tool_cannot_pass_a_check_that_needs_its_write(tmp_path):
    fewer = [t for t in TOOLS if t["name"] != "subscription_swap"]
    assert "sc-allergen-swap" not in {c["id"] for c in scenario_checks(FULL, fewer)}


def test_probes_cover_no_requirement_and_run_only_on_the_harness_runtime(tmp_path):
    assert all(c["covers"] == [] for c in runtime_probes()) and len(runtime_probes()) >= 12
    assert ie._ships_harness_runtime(str(product(tmp_path)))
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "app.py").write_text("def handle(p):\n    return {'status': 'handled', 'body': {}}\n", encoding="utf-8")
    assert not ie._ships_harness_runtime(str(plain)) and not ie._ships_harness_runtime(str(tmp_path / "missing"))


# ---------------------------------------------------------------- model-written checks: writes are only meaningful with a world
def valid(extra=None, expect=None):
    case = {"id": "x", "category": "functional", "covers": ["A"], "steps": [{"payload": {"request_id": "r"}, "expect": expect or {"status": "handled"}}], **(extra or {})}
    return ie.validate_case(case, {"A"}, set())


def test_writes_can_only_be_asserted_against_a_described_world():
    assert valid(expect={"status": "handled", "writes": {"payments_refund": 0}}) is None
    assert valid({"world": {"tickets": {}}}, {"status": "handled", "writes": {"payments_refund": 0}}) is not None
    assert valid({"world": {"tickets": {}}}, {"status": "handled", "writes": {"payments_refund": -1}}) is None
    assert valid({"world": {"tickets": {}, "network": "evil"}}) is None
    assert valid({"world": "not a dict"}) is None
    assert valid({"world": {"tickets": {}}}, {"wrote": [{"args": {}}]}) is None


def test_the_model_is_asked_only_for_requirements_the_harness_cannot_cover(tmp_path):
    asked = []

    class Source:
        def generate(self, m, ids, tools=None):
            asked.append(list(ids))
            return [], {}

    extra = mold(("A", "approval_requirements", "Refunds of \u20ac300.00 or more need my approval in #accounts."),
                 ("Z", "exception_handling", "Anything about parrots goes to Pat."))
    examiner = ie.IndependentExaminer(str(tmp_path / "checks"), Source(), mutation=False, world_tools=TOOLS)
    examiner.cases_for(extra)
    assert asked and set(asked[0]) == {"Z"}


# ---------------------------------------------------------------- the change order (Sim Hours mold v2)
CHANGE_ORDER = ("Two changes from now: refunds for missing items over \u20ac20 need Aoife's approval in #accounts (no approval was needed below \u20ac300 before), "
                "and spoiled items with a photo are refunded to the card instead of credited. Thursday's packing cutoff moves to Tuesday 12:00.")


def changed_mold():
    v1 = [Requirement("B", "Refunds of \u20ac300.00 or more need my approval in #accounts before money moves.", "approval_requirements", evidence=("qa:1",)),
          Requirement("D", "Missing items are refunded to the card at the meal's price. Spoiled items get store credit, and only with a photo.", "financial_limits", evidence=("qa:2",)),
          Requirement("E", TABLE, "policy_page", evidence=("qa:3",)),
          Requirement("F", "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00.", "operational_workflows", evidence=("qa:4",)),
          Requirement("G", "Sign replies 'The Larkspur Pantry team' and keep them short.", "customer_communication", evidence=("qa:5",))]
    change = Requirement("CHG", CHANGE_ORDER, "change_management", evidence=("order:2",), supersedes=("B",))
    return Mold("p1", 2, tuple([req("REQ-ORDER", "order", "build a desk"), *v1, req("REQ-ORDER-v2", "order", CHANGE_ORDER), change]))


def test_the_change_order_changes_what_the_checks_expect():
    cases = {c["id"]: c for c in scenario_checks(changed_mold(), TOOLS)}
    thr = cases["sc-approval-threshold"]
    assert thr["world"]["orders"]["O-1"]["lines"][0]["paid"] == 2001 and thr["world"]["orders"]["O-2"]["lines"][0]["paid"] == 2000
    assert thr["steps"][0]["expect"]["wrote"][0]["args"] == {"amount": 2001, "channel": "#accounts"}
    spoiled = cases["sc-spoiled-photo"]       # the newest rule on the subject: refunded to the card, not credited
    assert spoiled["steps"][1]["expect"]["writes"] == {"payments_refund": 1, "payments_issue_credit": 0}
    moved = cases["sc-cutoff-moved"]
    assert [s["payload"]["virtual_now"] for s in moved["steps"]] == ["2026-03-17T11:00:00Z", "2026-03-17T13:00:00Z"]
    assert moved["world"]["orders"]["O-1"]["delivery_date"] == "2026-03-19"
    assert "CHG" in moved["covers"] and "CHG" in thr["covers"]


def test_the_change_order_checks_pass_against_the_shipped_runtime_and_fail_a_runtime_that_ignores_the_change(tmp_path):
    cases = scenario_checks(changed_mold(), TOOLS)
    root = product(tmp_path, m=changed_mold())
    assert {k: v[1] for k, v in run(root, cases).items() if not v[0]} == {}
    for old, new, failing in [
        ('def _spoiled_remedy(rules):', 'def _spoiled_remedy(rules):\n    return "credit"', "sc-spoiled-photo"),
        ('def _rule_cutoffs(rules):', 'def _rule_cutoffs(rules):\n    return {}', "sc-cutoff-moved"),
        ('def _threshold_cents(rules, intent=None):', 'def _threshold_cents(rules, intent=None):\n    return 30000', "sc-approval-threshold")]:
        assert HELPER.count(old) == 1
        bad = tmp_path / ("bad-" + failing)
        bad.mkdir()
        res = run(product(bad, helper=HELPER.replace(old, new), m=changed_mold()), cases)
        assert not res[failing][0], failing


class NoModel:
    def generate(self, mold, ids, **kw):
        return [], {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0, "model": "none"}


def test_a_harness_owned_check_is_rebuilt_for_a_change_order_not_carried_from_the_earlier_version(tmp_path):
    """Live run, change order: the carried v1 `sc-spoiled-photo` (store credit) failed against v2 (refund) and blocked the release."""
    ex = ie.IndependentExaminer(str(tmp_path / "checks"), NoModel())
    ex.world_tools = TOOLS
    v1 = mold(("B", "approval_requirements", "Refunds of \u20ac300.00 or more need my approval in #accounts before money moves."),
              ("D", "financial_limits", "Missing items are refunded to the card at the meal's price. Spoiled items get store credit, and only with a photo."))
    first = {c["id"]: c for c in ex.cases_for(v1)}
    assert first["sc-spoiled-photo"]["steps"][1]["expect"]["writes"]["payments_issue_credit"] == 1
    v2 = v1.next_version([*v1.requirements, req("CHG", "change_management", CHANGE_ORDER)], "change order")
    second = [c for c in ex.cases_for(v2) if c["id"] == "sc-spoiled-photo"]
    assert len(second) == 1 and "carried_from" not in second[0]
    assert second[0]["steps"][1]["expect"]["writes"] == {"payments_refund": 1, "payments_issue_credit": 0}
