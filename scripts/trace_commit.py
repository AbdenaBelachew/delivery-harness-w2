"""Trace a product commit: trailers -> issue -> run -> stage ledger rows -> routing -> release row.

    python scripts/trace_commit.py <repo-path> <sha> [harness.sqlite3]

Prints what is on record and says "NOT RECORDED" for every link that is missing, instead of guessing.
Trailers are written by `src/harness/delivery/repo.py` (Product-Id, Product-Version, Issue, SimHours-Run, Stage).
"""
import re
import sqlite3
import subprocess
import sys


def trailers(repo: str, sha: str) -> dict:
    body = subprocess.run(["git", "-C", repo, "log", "-1", "--format=%B", sha], capture_output=True, text=True, check=True).stdout
    return dict(m.groups() for m in re.finditer(r"^([A-Z][A-Za-z-]+): (.*)$", body, re.M))


def trace(repo: str, sha: str, db: str | None) -> list[str]:
    t = trailers(repo, sha)
    out = [f"commit {sha}", *(f"  {k}: {v}" for k, v in t.items())]
    out.append("  issue link: " + (t["Issue"] if t.get("Issue", "none") != "none" else "NOT RECORDED (no Issue trailer)"))
    if not db:
        return out + ["  ledger/routing/release: NOT CHECKED (no database given)"]
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    run = t.get("SimHours-Run", "")
    rows = c.execute("SELECT stage,model,model_label,cost_usd,duration_ms,outcome FROM stage_ledger WHERE simhours_run_id=? OR commit_sha=?", (run, sha)).fetchall()
    out += [f"  ledger: {r}" for r in rows] or ["  ledger: NOT RECORDED (no stage_ledger row for this run or commit)"]
    rel = c.execute("SELECT release_id,version,repo,created_at FROM releases WHERE commit_sha=?", (sha,)).fetchall()
    out += [f"  release: {r}" for r in rel] or ["  release: NOT RECORDED"]
    out += [f"  routing change: {r}" for r in c.execute("SELECT previous_model,new_model,reason,cost_effect,time_effect FROM routing_changes")] or ["  routing change: none recorded"]
    return out


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    print("\n".join(trace(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)))
