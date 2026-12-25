"""Memory token cost evidence: runs the simulated market for 28 days (scripted test-double provider, SQLite in memory), then reports per agent the tokens in and out, the
context size, how much of it came from memory, and the cost; plus, day by day, how big the Conversation agent's context is for one prospect (does memory grow without bound?).

Honest limits, repeated in the output file: the provider is a TEST DOUBLE, so tokens are character-based estimates (chars/4) and cost is `unavailable`. This measures how much
memory the system puts in front of each agent; it is NOT a measurement of a language model's billing. Writes evals/results/<name>.json and refuses to overwrite it.

    PYTHONPATH=src python scripts/measure_memory_tokens.py --name interview_token_measurement"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from operator_agent.assemble import build
from operator_agent.db import OpDb
from operator_agent.evals.cases import Clock, H
from operator_agent.evals.framework import save, system_version
from operator_agent.evals.token_measurement import MEMORY_ITEMS, measure
from operator_agent.market.sim import MarketSim
from operator_agent.simulation.runner import SimRunner

ap = argparse.ArgumentParser()
ap.add_argument("--name", default="interview_token_measurement"); ap.add_argument("--days", type=int, default=28); ap.add_argument("--overwrite", action="store_true")
a = ap.parse_args()

clock, m = Clock(), MarketSim()
s = build(OpDb(":memory:"), market=m, now=clock)
r = SimRunner(s, m, clock, discovery={1: ["c010", "c001", "c006"]}, auto_approve={"submit_pilot_order", "offer_discount", "send_new_template"})
curve = []
for day in range(1, a.days + 1):
    r.run(1)
    b = s.builder.build(s.agents["agent-conversation"], {"prospect_id": "c010", "product_id": H})
    items = {i["name"]: i["tokens"] for i in b.manifest["items"]}
    curve.append({"day": day, "date": clock().date().isoformat(), "context_tokens": b.manifest["total_tokens"], "budget": b.manifest["budget"],
                  "memory_tokens": sum(v for k, v in items.items() if k in MEMORY_ITEMS), "items": items,
                  "messages_for_prospect": s.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id='c010'")[0] + s.db.one("SELECT COUNT(*) FROM op_inbox WHERE prospect_id='c010'")[0]})
report = {"what": "memory and context token cost over a simulated 28-day market", "days": a.days, "prospects": ["c010", "c001", "c006"],
          "provider": "scripted test double (no language model)", "token_counts": "estimates (characters / 4)", "cost": "unavailable: the test double reports no price",
          "per_agent": measure(s.db), "conversation_context_for_c010_by_day": curve,
          "peak_conversation_context_tokens": max(c["context_tokens"] for c in curve), "peak_memory_tokens": max(c["memory_tokens"] for c in curve),
          "system": system_version(), "all_as_expected": all(c["context_tokens"] <= c["budget"] for c in curve)}
p = save(report, a.name, overwrite=a.overwrite)
print("wrote", p)
for ag, x in report["per_agent"]["agents"].items():
    print(f"{ag:20s} calls {x['calls']:4d}  in {x['tokens_in_total']:7d}  out {x['tokens_out_total']:6d}  ctx mean {x['context_tokens_mean']:7.1f} (max {x['max_context_tokens']}/{x['context_budget']})  memory mean {x['memory_tokens_mean']:6.1f}  share {x['memory_share_of_context']:.0%}")
print("peak conversation context", report["peak_conversation_context_tokens"], "peak memory", report["peak_memory_tokens"], "within budget every day:", report["all_as_expected"])
