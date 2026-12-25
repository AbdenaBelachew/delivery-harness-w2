"""Token measurement from the traces: for every agent, how many tokens went in and out, what the context held (and how much of it came from memory), and what it cost.

Read-only over `op_traces`. The numbers are only as good as the provider that produced them: the scripted test double reports character-based ESTIMATES and no cost
(cost_basis `unavailable`); a live provider reports the gateway's own usage and cost (`actual`) or an estimate from configured prices (`estimated`). The report says which."""
import json
from collections import Counter, defaultdict

MEMORY_ITEMS = {"prospect_profile", "commitments", "message_history", "conversation", "research_history", "agreement"}     # context items read from prospect memory


def measure(db) -> dict:
    rows = db.all("SELECT agent_id, tokens_in, tokens_out, cost_usd, cost_basis, context_manifest FROM op_traces WHERE event='model_call' ORDER BY rowid")
    per = defaultdict(lambda: {"calls": 0, "tokens_in_total": 0, "tokens_out_total": 0, "cost_usd_total": 0.0, "costs_known": 0, "ctx": [], "mem": [], "budget": 0, "over_budget_calls": 0,
                               "items": defaultdict(list)})
    basis = Counter()
    for agent, tin, tout, cost, cb, man in rows:
        m = json.loads(man) if man else {"items": [], "total_tokens": 0, "budget": 0}
        a = per[agent]
        a["calls"] += 1; a["tokens_in_total"] += tin or 0; a["tokens_out_total"] += tout or 0
        if cost is not None:
            a["cost_usd_total"] += cost; a["costs_known"] += 1
        basis[cb or "unavailable"] += 1
        a["ctx"].append(m.get("total_tokens", 0)); a["budget"] = m.get("budget", 0)
        a["over_budget_calls"] += int(m.get("total_tokens", 0) > m.get("budget", 0))
        a["mem"].append(sum(i["tokens"] for i in m.get("items", []) if i["name"] in MEMORY_ITEMS))
        for i in m.get("items", []):
            a["items"][i["name"]].append(i["tokens"])
    agents = {}
    for ag, a in sorted(per.items()):
        n = a["calls"]
        agents[ag] = {"calls": n, "tokens_in_total": a["tokens_in_total"], "tokens_out_total": a["tokens_out_total"],
                      "cost_usd_total": round(a["cost_usd_total"], 6) if a["costs_known"] == n else None,       # None: at least one call has no cost, so no total is claimed
                      "context_tokens_mean": round(sum(a["ctx"]) / n, 1), "max_context_tokens": max(a["ctx"]), "context_budget": a["budget"], "over_budget_calls": a["over_budget_calls"],
                      "memory_tokens_mean": round(sum(a["mem"]) / n, 1), "memory_tokens_max": max(a["mem"]),
                      "memory_share_of_context": round(sum(a["mem"]) / sum(a["ctx"]), 3) if sum(a["ctx"]) else 0.0,
                      "item_tokens_mean": {k: round(sum(v) / len(v), 1) for k, v in sorted(a["items"].items())}}
    return {"calls": len(rows), "cost_basis": dict(basis), "agents": agents}
