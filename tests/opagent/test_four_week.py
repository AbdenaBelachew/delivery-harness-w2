"""Four-week simulation invariants (real market, real policy, real Week 2 front door; stubbed Week 2 build pipeline)."""
import hashlib
import json
from pathlib import Path
import pytest
from operator_agent.simulation.four_week import run

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def result(db_factory):
    r = run(db_factory=db_factory, write_outputs=False)
    return r


def test_invariants_hold_over_28_days(result):
    s = result["_system"]
    assert result["messages_sent_after_opt_out"] == 0 and result["opt_outs_recorded"] >= 2
    pilots = result["pilots"]["pilots"]
    assert result["pilot_orders_in_factory"] == len(pilots) == result["submit_order_calls"]          # no duplicate order, no duplicate call, despite the injected crash
    assert result["restart_recovery"]["crash_injected_after_factory_accepted"] and result["restart_recovery"]["reconciled_found"] == 1
    assert result["restart_recovery"]["operations_still_incomplete"] == []
    assert s.db.one("SELECT COUNT(*) FROM op_events WHERE status IN ('queued','processing') AND kind NOT IN ('heartbeat')")[0] == 0
    assert result["prospects_researched"] == 32
    assert s.db.one("SELECT COUNT(*) FROM op_messages m JOIN op_optouts o ON o.prospect_id=m.prospect_id WHERE m.sent_at>o.created_at")[0] == 0


def test_every_pilot_was_approved_confirmed_and_within_owner_cap(result):
    s = result["_system"]
    consumed = s.db.all("SELECT payload FROM op_approvals WHERE action_type='submit_pilot_order' AND status='consumed'")
    approved_refs = {json.loads(p)["pilot_ref"] for (p,) in consumed}
    assert {p["pilot_id"][len("pilot-"):] for p in result["pilots"]["pilots"]} <= approved_refs
    for p in result["pilots"]["pilots"]:
        a = s.mem.read("prospect", p["prospect_id"], ["authority"])
        assert a and a[0]["content"]["status"] == "confirmed"
    created = [r[0] for r in s.db.all("SELECT created_at FROM op_pilots ORDER BY created_at")]
    cap_day = "2026-01-20"                                                     # sim day 15: owner lowers max_pilot_orders to 2
    for i, t in enumerate(created):
        assert t < cap_day or i < 2, "a pilot was created after the owner lowered the cap although the cap was already reached"


def test_owner_script_effects_are_visible(result):
    s = result["_system"]
    assert s.reg.version("owner", s.owner.owner_id) == 3 and s.reg.version("product", "prod-delivery-harness") == 2        # policy + budget change; price change
    assert s.products["prod-delivery-harness"].approved_prices[0].amount_cents == 275000
    assert any("2750.00 USD" in b for (b,) in s.db.all("SELECT body FROM op_messages"))
    assert not any("2500.00 USD" in b for (b,) in s.db.all("SELECT body FROM op_messages WHERE sent_at >= '2026-01-15'"))           # no stale price after the change
    assert result["approvals"]["refused"] == 1
    ks = [r for r in s.db.all("SELECT detail, created_at FROM op_audit WHERE kind='kill_switch' ORDER BY id")]
    assert len(ks) == 2 and "engaged=True" in ks[0][0] and "engaged=False" in ks[1][0]
    during = s.db.one("SELECT COUNT(*) FROM op_messages WHERE sent_at>? AND sent_at<?", (ks[0][1], ks[1][1]))[0]
    before = s.db.one("SELECT COUNT(*) FROM op_messages WHERE sent_at>=? AND sent_at<=?", ("2026-01-12", ks[0][1]))[0]
    after = s.db.one("SELECT COUNT(*) FROM op_messages WHERE sent_at>=?", (ks[1][1],))[0]
    assert during == 0 and before > 0 and after > 0              # non-vacuous: work happened right before and resumed right after the engaged window


def test_goal_is_reported_as_measured_not_assumed(result):
    g = result["goal_achievement"]
    assert g["target"] == 5 and g["achieved"] == result["qualified_calls_booked"] == len(result["meetings"]) and g["met"] == (g["achieved"] >= 5)


def test_sales_agent_did_the_scheduling_and_commitments(result):
    assert result["model_usage"]["agent-sales"]["calls"] > 0
    s = result["_system"] if "_system" in result else None
    if s is not None:
        assert s.db.one("SELECT COUNT(*) FROM op_traces WHERE agent_id='agent-sales' AND event='model_call'")[0] > 0
        assert s.db.one("SELECT COUNT(*) FROM op_traces WHERE agent_id='agent-conversation' AND proposed_action LIKE '%book_meeting%'")[0] == 0


def test_simulation_is_reproducible(db_factory):
    keys = ["goal_achievement", "prospects_researched", "pipeline_stages", "messages_sent", "messages_received", "approvals", "pilot_orders_in_factory", "policy"]
    a = run(db_factory=db_factory, write_outputs=False)
    b = run(write_outputs=False)                                         # fresh storage, same seed/config
    for k in keys:
        assert a[k] == b[k], k


def test_committed_snapshots_and_traces_match_their_manifests():
    for wk in (1, 2, 3, 4):
        d = ROOT / "memory" / f"week_{wk}"
        m = json.loads((d / "MANIFEST.json").read_text())
        assert m["week"] == wk and m["sim_day"] == 7 * wk
        for name, meta in m["files"].items():
            raw = (d / name).read_text()
            assert hashlib.sha256(raw.encode()).hexdigest() == meta["sha256"], f"{d.name}/{name} was edited after generation"
    res = json.loads((ROOT / "evals/results/sim_seed42.json").read_text())
    assert sum(1 for _ in (ROOT / res["trace_export"]["path"]).open()) == res["trace_export"]["rows"]
    w4 = json.loads((ROOT / "memory/week_4/operational_memory.json").read_text())
    assert w4["messages_sent"] == res["messages_sent"]


def test_week_snapshots_reflect_progress():
    sent = [json.loads((ROOT / f"memory/week_{w}/operational_memory.json").read_text())["messages_sent"] for w in (1, 2, 3, 4)]
    assert sent == sorted(sent) and sent[0] < sent[-1]
    stages1 = {r["stage"] for r in json.loads((ROOT / "memory/week_1/pipeline.json").read_text())}
    assert "pilot_live" not in stages1
