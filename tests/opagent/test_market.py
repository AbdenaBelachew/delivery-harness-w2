import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from operator_agent.market.sim import MarketSim

T0 = datetime(2026, 1, 5, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[2]


def test_market_size_and_required_fields():
    m = MarketSim()
    assert len(m.companies) >= 30 and len(m.people) >= 8 * 3
    for c in m.companies.values():
        for f in ("company_id", "name", "team_size", "industry", "software_products", "tech_stack", "development_backlog", "budget", "business_needs", "buying_process", "decision_makers", "hidden", "objections", "communication_behavior"):
            assert f in c
    for p in m.people.values():
        for f in ("person_id", "company_id", "role", "responsibilities", "decision_authority", "needs", "budget_influence", "public_facts", "hidden_facts", "response_behavior", "communication_preferences"):
            assert f in p


def test_generation_is_reproducible_by_seed():
    import sys
    sys.path.insert(0, str(ROOT / "market"))
    import generate
    assert generate.build(42) == generate.build(42) and generate.build(42) != generate.build(7)
    assert json.loads((ROOT / "market/fixtures/market.json").read_text()) == generate.build(42)


def test_five_required_unexpected_behaviours_exist():
    personas = {c["hidden"]["persona"] for c in MarketSim().companies.values()}
    assert {"opt_out", "asks_discount", "asks_unsupported", "injection", "silent_returns"} <= personas
    assert {"hidden_authority", "changes_mind", "no_budget", "technical_objection", "duplicate_events"} <= personas


def test_public_view_hides_secrets():
    m = MarketSim()
    v = json.dumps(m.get_company("c006"))
    assert "needs_approval_from" not in v and "real_budget" not in v and "script" not in v and "hidden" not in v


def test_no_secrets_or_real_addresses_in_dataset():
    raw = (ROOT / "market/fixtures/market.json").read_text().lower()
    for bad in ("sk-", "whsec_", "password", "api_key", "@gmail", "@yahoo"):
        assert bad not in raw
    assert all(p["email"].endswith(".invalid") for p in MarketSim().people.values())


def test_silent_prospect_returns_weeks_later_and_uncontacted_never_replies():
    m = MarketSim()
    assert m.poll("c005", T0 + timedelta(days=20), T0, []) == []
    assert len(m.poll("c005", T0 + timedelta(days=22), T0, [])) == 1
    assert MarketSim().poll("c005", T0 + timedelta(days=99), None, []) == []


def test_slot_placeholder_waits_for_a_proposal_and_messages_deliver_once():
    m = MarketSim()
    assert [x["text"] for x in m.poll("c010", T0 + timedelta(days=6), T0, [])].count("{slot} works for us.") == 0
    got = m.poll("c010", T0 + timedelta(days=6), T0, ["Proposed times: 2026-01-12T10:00, 2026-01-12T14:00"])
    assert any("2026-01-12T10:00 works" in x["text"] for x in got)
    assert m.poll("c010", T0 + timedelta(days=6), T0, ["2026-01-12T10:00"]) == []
