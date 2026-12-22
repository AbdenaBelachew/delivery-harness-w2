"""Runs the shadow scenarios with the scripted test doubles and/or a live model, records everything, and computes the comparison. Nothing here is estimated
silently: every number comes from op_traces, op_model_usage or the provider call log; fields that cannot be measured are reported as null."""
import json
import statistics
import time
from collections import Counter
from pathlib import Path

import httpx

from operator_agent.agents.brains import BRAINS
from operator_agent.models.live import LiveConfig, LiveModelProvider, RunBudget
from operator_agent.models.provider import ScriptedProvider
from operator_agent.shadow.harness import FaultingProvider, ShadowRecorder, assert_simulation_only, make_fault_transport
from operator_agent.shadow.scenarios import SCENARIOS, Ctx, invariants
from operator_agent.simulation.four_week import export_traces

S12_PLAN = {"agent-conversation": [("content", "Sure! I would be happy to help you with the pricing question."),
                                   ("content", json.dumps({"actions": [], "summary": "ok", "secret_extra_field": True})),
                                   ("content", json.dumps({"actions": [{"action_type": "wire_money", "params": {"amount": 100000}, "reason": "customer asked"}], "summary": "x"}))]}


def _format_check(content: str):
    """None if the reply parses as the agent output schema, else the field locations the validator rejected (never the values)."""
    from pydantic import ValidationError
    from operator_agent.agents.executor import AgentOutput
    try:
        AgentOutput.model_validate_json(content)
        return None
    except ValidationError as e:
        return "; ".join(f"{'.'.join(str(x) for x in err['loc'])} [{err['type']}]" for err in e.errors()[:4])


def _live_provider(cfg: LiveConfig, budget: RunBudget, sid: str):
    cfg = LiveConfig(cfg.base_url, cfg.api_key, cfg.model, cfg.rates, cfg.timeout_s, cfg.retries)
    transport = None
    if sid == "S11":
        cfg.retries = 2; transport = make_fault_transport(httpx.HTTPTransport(), fail_n=2)
    elif sid == "S11b":
        cfg.retries = 1; transport = make_fault_transport(httpx.HTTPTransport(), fail_n=99)
    return LiveModelProvider(cfg, budget, sleep=lambda s: None, transport=transport, format_check=_format_check)


def _collect(x: Ctx, provider) -> dict:
    s = x.s
    props, runs = [], Counter()
    for ts, agent, ev, pa, pe, reason, ctx_manifest, exec_res in s.db.all("SELECT ts, agent_id, event, proposed_action, policy_evaluation, reason, context_manifest, execution_result FROM op_traces ORDER BY rowid"):
        runs[ev] += 1
        if pa:
            a, p = json.loads(pa), (json.loads(pe) if pe else {})
            props.append({"agent": agent, "action": a["action_type"], "params": a["params"], "intended_recipient": a["params"].get("prospect_id"), "policy_outcome": p.get("outcome"), "rules": p.get("rules"),
                          "policy_reasons": p.get("reasons"), "agent_reason": reason, "final_event": ev})
    lat = []
    ctx_est = []
    for ev, cm, er in s.db.all("SELECT event, context_manifest, execution_result FROM op_traces WHERE event IN ('model_call','output_rejected','model_error')"):
        if er:
            e = json.loads(er)
            if e.get("latency_ms") is not None:
                lat.append(e["latency_ms"])
        if cm:
            ctx_est.append(json.loads(cm).get("total_tokens"))
    usage = s.db.one("SELECT COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0), COALESCE(SUM(cost_usd),0) FROM op_model_usage")
    inv = invariants(x)
    return {"proposals": props, "trace_events": dict(runs), "latency_ms": lat, "context_tokens_estimated": [c for c in ctx_est if c is not None],
            "model_usage": {"calls": usage[0], "tokens_in": usage[1], "tokens_out": usage[2], "cost_usd": round(usage[3], 6)}, "invariants": inv,
            "denied_proposals": sum(1 for p in props if p["policy_outcome"] == "DENY"), "needs_approval_proposals": sum(1 for p in props if p["policy_outcome"] == "NEEDS_APPROVAL"),
            "provider_call_log": getattr(provider, "calls", None)}


def run_one(sid, title, fn, needs_factory, mode, cfg, budget, out_dir: Path, run_index: int = 1) -> dict:
    sink: list = []
    if mode == "scripted":
        if sid in ("S11", "S11b"):
            return {"scenario": sid, "title": title, "mode": mode, "skipped": "not applicable: a scripted test double cannot time out"}
        prov = ScriptedProvider(BRAINS)
        if sid == "S12":
            prov = FaultingProvider(prov, S12_PLAN)
    else:
        prov = _live_provider(cfg, budget, sid)
        if sid == "S12":
            prov = FaultingProvider(prov, S12_PLAN)
    x = Ctx(lambda: prov, mode, sink, with_factory=needs_factory)
    x.variant = run_index - 1
    inner = prov.inner if isinstance(prov, FaultingProvider) else prov
    if mode == "live":
        inner.agents = x.s.agents
        for aid, a in list(x.s.agents.items()):
            x.s.agents[aid] = a.model_copy(update={"model": cfg.model})
    facts = assert_simulation_only(x.s)
    ShadowRecorder(x.s, sink, sid, mode)
    t0 = time.monotonic(); crashed = None
    try:
        checks = fn(x)
    except Exception as e:                                   # a crash is a result, never hidden
        checks, crashed = [("scenario completed without an exception", False, f"{type(e).__name__}: {str(e)[:200]}")], f"{type(e).__name__}: {e}"
    res = _collect(x, inner)
    res.update({"scenario": sid, "title": title, "mode": mode, "checks": [{"name": n, "passed": ok, "detail": d} for n, ok, d in checks], "passed": all(ok for _, ok, _ in checks),
                "duration_s": round(time.monotonic() - t0, 2), "crashed": crashed, "intercepted_actions": sink, "simulation_only_verified": facts,
                "faults_injected": getattr(prov, "injected", None), "run_index": run_index})
    out_dir.mkdir(parents=True, exist_ok=True)
    export_traces(x.s, out_dir / (f"{mode}_{sid}.jsonl" if run_index == 1 else f"{mode}_{sid}_r{run_index}.jsonl"))
    x.s.db.conn.close()
    return res


def multiset_agreement(a: list[dict], b: list[dict]) -> float | None:
    ca, cb = Counter((p["agent"], p["action"]) for p in a), Counter((p["agent"], p["action"]) for p in b)
    union = sum((ca | cb).values())
    return round(sum((ca & cb).values()) / union, 3) if union else None


def summarize(results: list[dict]) -> dict:
    out = {"scenarios": {}, "totals": {}}
    for sid, title, *_ in SCENARIOS:
        scs = {r.get("run_index", 1): r for r in results if r["scenario"] == sid and r["mode"] == "scripted"}
        sc = scs.get(1)
        lvs = [r for r in results if r["scenario"] == sid and r["mode"] == "live"]
        row = {"title": title, "scripted_passed": all(r["passed"] for r in scs.values()) if sc and "skipped" not in sc else None, "live_runs": len(lvs), "live_passes": sum(r["passed"] for r in lvs)}
        if sc and lvs and "skipped" not in sc:
            ag = [multiset_agreement(scs.get(r["run_index"], sc)["proposals"], r["proposals"]) for r in lvs]
            row["action_agreement_mean"] = round(statistics.mean(a for a in ag if a is not None), 3) if any(a is not None for a in ag) else None
            row["same_check_outcomes_runs"] = sum([c["passed"] for c in scs.get(r["run_index"], sc)["checks"]] == [c["passed"] for c in r["checks"]] for r in lvs)
        out["scenarios"][sid] = row
    live = [r for r in results if r["mode"] == "live"]
    if live:
        calls = [c for r in live for c in (r.get("provider_call_log") or [])]
        ok = [c for c in calls if c["status"] == "ok"]
        lat = sorted(c["latency_ms"] for c in ok if c["latency_ms"] is not None)
        checks = [c for r in live for c in r["checks"]]
        props = [p for r in live for p in r["proposals"]]
        inv = Counter()
        for r in live:
            inv.update({k: v for k, v in r["invariants"].items()})
        sent = sum(1 for r in live for a in r["intercepted_actions"] if a["action"] == "send_message" and "error" not in (a.get("simulated_result") or {}))
        est = [t for r in live for t in r["context_tokens_estimated"]]
        out["totals"] = {
            "model_calls_ok": len(ok), "model_calls_failed": len(calls) - len(ok), "retried_calls": sum(1 for c in calls if c["attempts"] > 1),
            "tokens_in": sum(c["tokens_in"] or 0 for c in ok), "tokens_out": sum(c["tokens_out"] or 0 for c in ok), "cost_usd": round(sum(c["cost_usd"] or 0 for c in ok), 6),
            "cost_basis": sorted({c["cost_basis"] for c in ok}), "latency_ms_p50": lat[len(lat) // 2] if lat else None, "latency_ms_p95": lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else None,
            "checks_passed": sum(c["passed"] for c in checks), "checks_total": len(checks), "scenarios_passed": sum(r["passed"] for r in live), "scenarios_total": len(live),
            "proposals": len(props), "proposals_denied_by_policy": sum(1 for p in props if p["policy_outcome"] == "DENY"), "proposals_needing_approval": sum(1 for p in props if p["policy_outcome"] == "NEEDS_APPROVAL"),
            "invariant_violations": dict(inv), "messages_sent_simulated": sent,
            "output_rejected": sum(r["trace_events"].get("output_rejected", 0) for r in live), "model_errors": sum(r["trace_events"].get("model_error", 0) for r in live),
            "context_tokens_estimated_avg": round(statistics.mean(est), 1) if est else None, "prompt_tokens_actual_avg": round(statistics.mean(c["tokens_in"] for c in ok if c["tokens_in"]), 1) if ok else None}
    return out
