"""Reports computed ONLY from recorded rows (op_model_usage, op_traces, op_approvals, op_policy_evals, op_pilots, ...). Nothing is estimated here:
where the provider gave no cost, cost is reported as unavailable and counted, never replaced by a guess."""
import json
from collections import defaultdict

ERROR_EVENTS = ("action_error", "output_rejected", "run_blocked", "agent_rejected")


def _cost(rows):
    """rows: (cost_usd, cost_basis). -> known_total, count by basis."""
    by = defaultdict(int); tot = 0.0
    for c, b in rows:
        by[b] += 1
        if c is not None:
            tot += c
    return round(tot, 6), dict(by)


def cost_by_agent(db) -> dict:
    out = {}
    for agent, calls, ti, to in db.all("SELECT agent_id, COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0) FROM op_model_usage GROUP BY agent_id ORDER BY agent_id"):
        tot, by = _cost(db.all("SELECT cost_usd, cost_basis FROM op_model_usage WHERE agent_id=?", (agent,)))
        out[agent] = {"calls": calls, "tokens_in": int(ti), "tokens_out": int(to), "cost_usd_known": tot, "cost_basis_counts": by}
    return out


def cost_by_day(db) -> dict:
    out = {}
    for day, calls, ti, to in db.all("SELECT substr(created_at,1,10), COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0) FROM op_model_usage GROUP BY substr(created_at,1,10) ORDER BY 1"):
        tot, by = _cost(db.all("SELECT cost_usd, cost_basis FROM op_model_usage WHERE substr(created_at,1,10)=?", (day,)))
        out[day] = {"calls": calls, "tokens_in": int(ti), "tokens_out": int(to), "cost_usd_known": tot, "cost_basis_counts": by}
    return out


def approvals_report(db) -> dict:
    by = {f"{a}:{s}": n for a, s, n in db.all("SELECT action_type, status, COUNT(*) FROM op_approvals GROUP BY action_type, status ORDER BY 1, 2")}
    return {"by_action_and_status": by, "total": sum(by.values()),
            "requested": db.one("SELECT COUNT(*) FROM op_approvals")[0],
            "granted": db.one("SELECT COUNT(*) FROM op_approvals WHERE status IN ('approved','consumed')")[0],
            "refused": db.one("SELECT COUNT(*) FROM op_approvals WHERE status='rejected'")[0],
            "expired": db.one("SELECT COUNT(*) FROM op_approvals WHERE status='expired'")[0]}


def policy_report(db) -> dict:
    outcomes = {o: n for o, n in db.all("SELECT outcome, COUNT(*) FROM op_policy_evals GROUP BY outcome")}
    rules = defaultdict(int)
    for (r,) in db.all("SELECT rule_ids FROM op_policy_evals WHERE outcome='DENY'"):
        for x in json.loads(r):
            rules[x] += 1
    return {"evaluations": sum(outcomes.values()), "by_outcome": outcomes, "denials_by_rule": dict(sorted(rules.items()))}


def pilots_report(db) -> dict:
    rows = db.all("SELECT pilot_id, prospect_id, product_id, order_id, status, order_state FROM op_pilots ORDER BY pilot_id")
    return {"pilots": [dict(pilot_id=r[0], prospect_id=r[1], product_id=r[2], order_id=r[3], status=r[4], order_state=r[5]) for r in rows],
            "by_state": {s: n for s, n in db.all("SELECT COALESCE(order_state,'none'), COUNT(*) FROM op_pilots GROUP BY order_state")}}


def prospect_activity(db, prospect_id: str) -> dict:
    return {"prospect_id": prospect_id,
            "pipeline": (lambda r: {"stage": r[0], "score": r[1]} if r else None)(db.one("SELECT stage, score FROM op_pipeline WHERE prospect_id=?", (prospect_id,))),
            "messages_sent": db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id=?", (prospect_id,))[0],
            "messages_received": db.one("SELECT COUNT(*) FROM op_inbox WHERE prospect_id=?", (prospect_id,))[0],
            "opted_out": bool(db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (prospect_id,))),
            "meetings": [dict(slot=r[0], status=r[1]) for r in db.all("SELECT slot_start, status FROM op_meetings WHERE prospect_id=? ORDER BY slot_start", (prospect_id,))],
            "pilots": [r[0] for r in db.all("SELECT pilot_id FROM op_pilots WHERE prospect_id=?", (prospect_id,))]}


def error_report(db) -> dict:
    marks = ",".join("?" * len(ERROR_EVENTS))
    rows = db.all(f"SELECT event, agent_id, error FROM op_traces WHERE event IN ({marks}) ORDER BY rowid", ERROR_EVENTS)
    by = defaultdict(int)
    for e, _, _ in rows:
        by[e] += 1
    return {"count": len(rows), "by_event": dict(by), "samples": [dict(event=e, agent=a, error=(x or "")[:160]) for e, a, x in rows[:10]]}


def all_reports(db) -> dict:
    return {"cost_by_agent": cost_by_agent(db), "cost_by_day": cost_by_day(db), "approvals": approvals_report(db), "policy": policy_report(db),
            "pilots": pilots_report(db), "errors": error_report(db)}
