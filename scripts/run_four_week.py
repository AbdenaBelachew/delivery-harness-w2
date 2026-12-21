"""PYTHONPATH=src python scripts/run_four_week.py [--pg-dsn DSN]  -> memory/week_N/, traces/sim_<name>.jsonl, evals/results/sim_<name>.json"""
import argparse, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from operator_agent.simulation.four_week import run
ap = argparse.ArgumentParser(); ap.add_argument("--pg-dsn")
a = ap.parse_args()
fac = None
if a.pg_dsn:
    import uuid
    from operator_agent.db import PgDb
    schema = "sim_" + uuid.uuid4().hex[:8]
    fac = lambda: PgDb(a.pg_dsn, schema)
t = time.time(); r = run(db_factory=fac); r.pop("_system")
print(f"backend={r['backend']} goal={r['goal_achievement']} pilots={len(r['pilots']['pilots'])} messages_sent={r['messages_sent']} traces={r['traces']} in {time.time()-t:.0f}s")
