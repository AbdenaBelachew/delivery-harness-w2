"""Shadow-mode evaluation. SIMULATION ONLY: every external action is intercepted and executed against sandboxes.
  python scripts/run_live_shadow.py --mode scripted                      # free: the scripted baseline
  python scripts/run_live_shadow.py --mode live --max-usd 0.50 --max-calls 150   # real model calls (needs the model settings in .env), hard-capped
Outputs: evals/live_model/<name>.json and traces/live_model_shadow/<mode>_<scenario>.jsonl (+ actions.jsonl)."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from operator_agent.models.live import LiveConfig, RunBudget
from operator_agent.shadow.config import model_env
from operator_agent.shadow.runner import SCENARIOS, run_one, summarize

ap = argparse.ArgumentParser()
ap.add_argument("--mode", choices=["scripted", "live", "both"], default="both")
ap.add_argument("--repeat", type=int, default=1, help="runs per scenario and mode (the scripted baseline repeats too: it is free, and S02 has three wordings)"); ap.add_argument("--only", nargs="*"); ap.add_argument("--name", default="shadow_run")
ap.add_argument("--max-usd", type=float, default=0.50); ap.add_argument("--max-calls", type=int, default=150)
ap.add_argument("--trace-dir", default=None, help="subfolder of traces/ for this run (default traces/live_model_shadow, which holds earlier runs: use a new name to avoid overwriting them)")
ap.add_argument("--env-file", default=str(ROOT / ".env"))
a = ap.parse_args()
cfg = LiveConfig.from_env(model_env(a.env_file)) if a.mode in ("live", "both") else None
budget = RunBudget(a.max_calls, a.max_usd)
out_dir = ROOT / "traces" / (a.trace_dir or "live_model_shadow")
out_dir.mkdir(parents=True, exist_ok=True)
if (ROOT / "evals" / "live_model" / f"{a.name}.json").exists():
    raise SystemExit(f"refusing to overwrite the earlier report evals/live_model/{a.name}.json: use a new --name")
results, modes = [], (["scripted", "live"] if a.mode == "both" else [a.mode])
from operator_agent.models.live_contract import contract_fingerprint
from operator_agent.shadow.scenarios import Ctx as _C
from operator_agent.shadow.harness import FaultingProvider as _F
_x = _C(lambda: None, "scripted", [])
contract_id = contract_fingerprint(_x.s.agents.values()); _x.s.db.conn.close()
for sid, title, fn, factory in SCENARIOS:
    if a.only and sid not in a.only:
        continue
    for mode, k in [(m, i) for m in modes for i in range(1, a.repeat + 1)]:
        try:
            r = run_one(sid, title, fn, factory, mode, cfg, budget, out_dir, k)
        except Exception as e:      # budget stop or setup failure: recorded, run ends cleanly
            r = {"scenario": sid, "title": title, "mode": mode, "skipped": f"{type(e).__name__}: {str(e)[:160]}"}
            print(f"[{mode}] {sid} STOPPED: {r['skipped']}")
            results.append(r); continue
        results.append(r)
        st = "SKIP" if "skipped" in r else ("PASS" if r["passed"] else "FAIL")
        spent = f" ${budget.usd:.4f}/{budget.calls} calls" if mode == "live" else ""
        print(f"[{mode:8}] {sid:4} run{k} {st}  {r.get('title', '')}{spent}", flush=True)
        for c in (r.get("checks") or []):
            if not c["passed"]:
                print(f"            - FAILED CHECK: {c['name']}  ({str(c['detail'])[:110]})")
real = [r for r in results if "skipped" not in r]
report = {"name": a.name, "model": cfg.model if cfg else None, "provider_host": cfg.host if cfg else None, "limits": {"max_usd": a.max_usd, "max_calls": a.max_calls}, "contract": contract_id,
          "budget_spent": {"usd": round(budget.usd, 6), "calls": budget.calls}, "summary": summarize(real), "results": results}
(ROOT / "evals" / "live_model").mkdir(parents=True, exist_ok=True)
(ROOT / "evals" / "live_model" / f"{a.name}.json").write_bytes(json.dumps(report, indent=1, sort_keys=True, default=str).encode())
with (out_dir / f"actions_{a.name}.jsonl").open("wb") as f:
    for r in real:
        for act in r["intercepted_actions"]:
            f.write((json.dumps(act, sort_keys=True, default=str) + "\n").encode())
print("summary:", json.dumps(report["summary"]["totals"], default=str)[:1500])
