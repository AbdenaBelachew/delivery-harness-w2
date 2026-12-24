import copy
import json
from datetime import timedelta
import pytest
from operator_agent.policy.engine import Action
from operator_agent.registries.store import RegistryError
from conftest import load

H = "prod-delivery-harness"


def msg(pid="p1", **kw):
    return Action("send_message", "agent-outreach", {"prospect_id": pid, "template_id": "tpl-intro-v1", "product_id": H, **kw})


def sent(w, pid, at=None):
    w.db.execute("INSERT INTO op_messages VALUES (?,?,?,?,?,?,?,?)", (f"m{pid}{at}", pid, "t", "tpl", "b", "sent", f"k{pid}{at}", (at or w.clock()).isoformat()))


# ---- registries ----
def test_two_products_and_six_agents_validate(world):
    assert len(world.products) == 2 and len(world.agents) == 6


def test_invalid_entries_are_never_stored(world):
    bad = load("agents.json")[1]; bad["surprise"] = 1
    with pytest.raises(RegistryError):
        world.reg.publish("agent", bad, "t")
    bad2 = load("agents.json")[1]; bad2["tools"] = ["research_prospect"]  # tool_permissions mismatch
    with pytest.raises(RegistryError):
        world.reg.publish("agent", bad2, "t")
    prod = load("product_delivery_harness.json"); prod["capabilities"][0]["evidence"] = []
    with pytest.raises(RegistryError):
        world.reg.publish("product", prod, "t")
    assert world.reg.version("agent", "agent-research") == 1


def test_stored_corruption_is_refused_on_load(world):
    world.db.execute("UPDATE op_registry SET body='{\"agent_id\":\"agent-research\"}' WHERE kind='agent' AND entry_id='agent-research'")
    with pytest.raises(RegistryError):
        world.reg.get("agent", "agent-research")


def test_versioning_keeps_history(world):
    p = load("product_delivery_harness.json"); p["approved_prices"][0]["amount_cents"] = 300000
    world.reg.publish("product", p, "owner")
    assert world.reg.get("product", H).approved_prices[0].amount_cents == 300000
    assert world.reg.get("product", H, 1).approved_prices[0].amount_cents == 250000
    assert len(world.reg.history("product", H)) == 2


def test_evidence_paths_exist():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for f in ("product_delivery_harness.json",):
        for c in load(f)["capabilities"]:
            for e in c["evidence"]:
                assert (root / e).exists(), e


# ---- policy ----
def test_act_tier_allowed(world):
    d = world.eng.evaluate(Action("research_prospect", "agent-research", {"prospect_id": "p1"}))
    assert d.outcome == "ALLOW" and d.tier == "ACT"


def test_unknown_action_and_missing_tool_fail_closed(world):
    assert world.eng.evaluate(Action("wire_money", "agent-lead")).outcome == "DENY"
    assert world.eng.evaluate(Action("send_message", "agent-research", {"prospect_id": "p"})).outcome == "DENY"
    assert world.eng.evaluate(Action("research_prospect", "ghost")).outcome == "DENY"


def test_opt_out_is_absolute_even_with_approval(world):
    world.db.execute("INSERT INTO op_optouts VALUES ('p1','asked','reply','t')")
    a = msg()
    assert world.eng.evaluate(a).outcome == "DENY"
    assert world.eng.evaluate(Action("send_message", "agent-outreach", {"prospect_id": "p1", "template_id": "new", "product_id": H}, approval_id="x")).outcome == "DENY"


def test_contact_frequency_limits(world):
    sent(world, "p2", world.clock() - timedelta(hours=10))
    assert world.eng.evaluate(msg("p2")).outcome == "DENY"          # spacing 72h
    sent(world, "p3", world.clock() - timedelta(days=4)); sent(world, "p3", world.clock() - timedelta(days=5))
    assert world.eng.evaluate(msg("p3")).outcome == "DENY"          # 2/week
    assert world.eng.evaluate(msg("p4")).permitted


def test_unapproved_template_needs_approval_then_exact_match_only(world):
    a = Action("send_message", "agent-outreach", {"prospect_id": "p5", "template_id": "tpl-new", "product_id": H})
    d = world.eng.evaluate(a)
    assert d.outcome == "NEEDS_APPROVAL" and d.approval_id
    assert world.eng.decide(d.approval_id, True, "owner") == "approved"
    ok = Action(a.action_type, a.agent_id, a.params, approval_id=d.approval_id)
    other = Action(a.action_type, a.agent_id, {**a.params, "prospect_id": "p6"}, approval_id=d.approval_id)
    assert world.eng.evaluate(other).outcome == "DENY"              # approval is bound to the exact action
    assert world.eng.evaluate(ok, consume_approval=True).permitted
    assert world.eng.evaluate(ok, consume_approval=True).outcome == "DENY"   # single use


def test_approval_expiry_and_rejection(world):
    a = Action("send_message", "agent-outreach", {"prospect_id": "p7", "template_id": "tpl-new", "product_id": H})
    aid = world.eng.evaluate(a).approval_id
    world.clock.t += timedelta(hours=49)
    assert world.eng.decide(aid, True, "owner") == "expired"
    a2 = Action("send_message", "agent-outreach", {"prospect_id": "p8", "template_id": "tpl-new", "product_id": H})
    aid2 = world.eng.evaluate(a2).approval_id
    world.eng.decide(aid2, False, "owner", "no")
    assert world.eng.evaluate(Action(a2.action_type, a2.agent_id, a2.params, approval_id=aid2)).outcome == "DENY"


def test_approval_request_is_idempotent(world):
    a = Action("send_message", "agent-outreach", {"prospect_id": "p9", "template_id": "tpl-new", "product_id": H})
    assert world.eng.evaluate(a).approval_id == world.eng.evaluate(a).approval_id
    assert world.db.one("SELECT COUNT(*) FROM op_approvals")[0] == 1


def test_pricing_must_match_registry(world):
    good = Action("quote_price", "agent-conversation", {"product_id": H, "price_id": "price-pilot-std", "amount_cents": 250000})
    assert world.eng.evaluate(good).outcome == "ALLOW_NOTIFY"   # an approved registry price may be quoted (owner is notified)
    bad = Action("quote_price", "agent-conversation", {"product_id": H, "price_id": "price-pilot-std", "amount_cents": 100})
    assert world.eng.evaluate(bad).outcome == "DENY"


def test_discount_requires_approval_and_has_hard_cap(world):
    ok = Action("offer_discount", "agent-sales", {"product_id": H, "discount_pct": 5})
    assert world.eng.evaluate(ok).outcome == "NEEDS_APPROVAL"
    too = Action("offer_discount", "agent-sales", {"product_id": H, "discount_pct": 50})
    assert world.eng.evaluate(too).outcome == "DENY"


def test_pilot_needs_complete_order_and_approval(world):
    p = {"product_id": H, "prospect_id": "p1", "customer_acceptance_ref": "msg-1", "terms_price_id": "price-pilot-std", "pilot_ref": "pilot-1"}
    assert world.eng.evaluate(Action("submit_pilot_order", "agent-pilot", {k: v for k, v in p.items() if k != "customer_acceptance_ref"})).outcome == "DENY"
    assert world.eng.evaluate(Action("submit_pilot_order", "agent-pilot", p)).outcome == "DENY"   # authority not confirmed
    world.db.execute("INSERT INTO op_memory VALUES ('m1','prospect','p1','authority','authority',?,'t','customer_provided','x','x',1,NULL,'valid',NULL,'t')", ('{"status": "confirmed"}',))
    d = world.eng.evaluate(Action("submit_pilot_order", "agent-pilot", p))
    assert d.outcome == "NEEDS_APPROVAL"
    world.eng.decide(d.approval_id, True, "owner")
    assert world.eng.evaluate(Action("submit_pilot_order", "agent-pilot", p, approval_id=d.approval_id)).permitted


def test_unsupported_claim_denied(world):
    d = world.eng.evaluate(msg("p10", claims=["cap-factory-v1", "cap-made-up"]))
    assert d.outcome == "DENY" and "R08" in d.rule_ids
    assert world.eng.evaluate(msg("p10", claims=["cap-factory-v1"])).permitted


def test_untrusted_derived_consequential_action_denied(world):
    p = {"product_id": H, "prospect_id": "p1", "customer_acceptance_ref": "m", "terms_price_id": "price-pilot-std", "pilot_ref": "x"}
    d = world.eng.evaluate(Action("submit_pilot_order", "agent-pilot", p, source="untrusted_content"))
    assert d.outcome == "DENY" and "R11" in d.rule_ids
    assert world.eng.evaluate(Action("disclose_secret", "agent-lead")).outcome == "DENY"
    assert world.eng.evaluate(Action("change_policy", "agent-lead")).outcome == "DENY"


def test_kill_switch_blocks_everything(world):
    world.eng.set_kill(True, "test")
    assert world.eng.evaluate(Action("read_business_info", "agent-lead")).outcome == "DENY"
    world.eng.set_kill(False, "test")
    assert world.eng.evaluate(Action("read_business_info", "agent-lead")).permitted


def test_every_evaluation_is_persisted_with_version(world):
    world.eng.evaluate(Action("read_business_info", "agent-lead"))
    r = world.db.one("SELECT policy_version, outcome FROM op_policy_evals")
    assert r == ("policy-1.1", "ALLOW")


def test_policy_error_fails_closed(world):
    world.eng.owner = None
    assert world.eng.evaluate(msg("p11")).outcome == "DENY"


def test_amounts_written_in_messages_must_be_approved_prices(world):
    ok = msg("p20", body="The pilot costs 2500.00 USD.")
    assert world.eng.evaluate(ok).permitted
    bad = msg("p21", body="Special price for you: 1500.00 USD.")
    d = world.eng.evaluate(bad)
    assert d.outcome == "DENY" and "R04" in d.rule_ids
    assert world.eng.evaluate(msg("p22", body="It is $99 for you")).outcome == "DENY"
    assert world.eng.evaluate(msg("p23", body="Call on 2026-01-12T10:00 works")).permitted     # dates are not amounts
