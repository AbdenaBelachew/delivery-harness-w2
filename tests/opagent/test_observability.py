import io
import json
import logging
from operator_agent.observability import reports
from operator_agent.observability.jsonlog import setup_logging

H = "prod-delivery-harness"


def test_reports_reflect_recorded_rows_and_never_invent_cost(sim):
    runner, s = sim(discovery={1: ["c010", "c002"]}, auto_approve={"submit_pilot_order"})
    runner.run(12)
    r = reports.all_reports(s.db)
    n_usage = s.db.one("SELECT COUNT(*) FROM op_model_usage")[0]
    assert sum(a["calls"] for a in r["cost_by_agent"].values()) == n_usage == sum(d["calls"] for d in r["cost_by_day"].values())
    for a in r["cost_by_agent"].values():
        assert a["cost_usd_known"] == 0 and a["cost_basis_counts"] == {"unavailable": a["calls"]}     # scripted provider reports no cost: not invented
    assert r["approvals"]["requested"] == s.db.one("SELECT COUNT(*) FROM op_approvals")[0]
    assert r["policy"]["evaluations"] == s.db.one("SELECT COUNT(*) FROM op_policy_evals")[0]
    assert reports.prospect_activity(s.db, "c010")["messages_sent"] >= 2
    assert {p["pilot_id"] for p in r["pilots"]["pilots"]} == {x[0] for x in s.db.all("SELECT pilot_id FROM op_pilots")}


def test_error_report_counts_error_traces(sysm):
    sysm.executor.run("ghost", {}, "x")
    sysm.executor.run("agent-research", {"prospect_id": "p1", "product_id": H}, "new_prospect", {"payload": {"prospect_id": "p1"}}, run_id="r")
    e = reports.error_report(sysm.db)
    assert e["by_event"].get("agent_rejected") == 1


def test_json_logging_is_structured_and_redacts():
    buf = io.StringIO()
    log = setup_logging(stream=buf)
    log.info("call with Authorization: Bearer abcdefghijkl12345 done", extra={"fields": {"api_key": "api_key=sk-abcdef123456789"}})
    line = json.loads(buf.getvalue())
    assert line["level"] == "INFO" and "abcdefghijkl12345" not in buf.getvalue() and "sk-abcdef123456789" not in buf.getvalue()
