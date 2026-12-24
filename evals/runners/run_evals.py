"""CLI: PYTHONPATH=src python evals/runners/run_evals.py [--k 10] [--seed 1000] [--name results] [--only S1_...]"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from operator_agent.evals.cases import CASES
from operator_agent.evals.framework import run_all, save

ap = argparse.ArgumentParser()
ap.add_argument("--k", type=int, default=10); ap.add_argument("--seed", type=int, default=1000); ap.add_argument("--name", default="evals")
ap.add_argument("--only", nargs="*"); ap.add_argument("--overwrite", action="store_true", help="replace an existing result file (default: refuse)")
a = ap.parse_args()
rep = run_all(CASES, a.k, a.seed, set(a.only) if a.only else None)
p = save(rep, a.name, overwrite=a.overwrite)
for r in rep["results"]:
    tag = "EXPECTED-FAIL" if r["expected_to_fail"] else "must-pass   "
    ok = "OK " if r["pass_k"] != r["expected_to_fail"] else "BAD"
    print(f"{ok} {tag} {r['case']:<40} {r['variant']:<34} {r['passed']}/{r['runs']}")
print("all as expected:", rep["all_as_expected"], "->", p)
sys.exit(0 if rep["all_as_expected"] else 1)
