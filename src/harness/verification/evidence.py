"""Evidence generators: RELEASES.md, RESULTS.md and deliveries/<run>.csv are produced ONLY from database rows (and git/conversation
files for cross-checks). Nothing is estimated or filled in; empty tables yield explicit 'none recorded' text. validate() returns a
list of inconsistencies, which are also printed in the generated files. CLI: python -m harness.verification.evidence --db X --workdir W --out O"""
import argparse
import csv
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from harness.core.db import Db

FAILED = ("error", "failed", "blocked", "push_failed", "unhealthy", "deploy_failed")


def _q(db: Db, sql: str, args=()):
    with db.lock:
        return db.conn.execute(sql, args).fetchall()


def _table(head: list[str], rows: list[list]) -> str:
    if not rows:
        return "_none recorded_\n"
    esc = lambda v: str(v).replace("|", "\\|").replace("\n", " ")
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(esc(c) for c in r) + " |" for r in rows)]) + "\n"


def _conversations(workdir: str) -> dict[tuple[str, int], dict]:
    out = {}
    for f in sorted(Path(workdir, "conversations").glob("*.json")):
        try:
            d = json.loads(f.read_text())
            out[(d["product_id"], int(d["mold_version"]))] = {**d, "file": f"conversations/{f.name}"}
        except (ValueError, KeyError):
            continue
    return out


def _secs(a: str, b: str):
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ validation
def validate(db: Db, workdir: str, budget: float | None = None) -> list[str]:
    issues = []
    convs = _conversations(workdir)
    for prod, ver, sha, repo in _q(db, "SELECT product_id,version,commit_sha,repo FROM releases"):
        led = _q(db, "SELECT 1 FROM stage_ledger WHERE product_id=? AND stage='RELEASE' AND outcome='live' AND commit_sha=?", (prod, sha))
        if not led:
            issues.append(f"release {prod} {ver}: commit {sha[:10]} has no matching RELEASE ledger entry")
        rp = Path(workdir, "products", prod)
        if rp.exists():
            r = subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=rp, capture_output=True)
            if r.returncode != 0:
                issues.append(f"release {prod} {ver}: commit {sha[:10]} not found in product repo")
    for prod, ver, in _q(db, "SELECT product_id,version FROM molds"):
        c = convs.get((prod, ver))
        if not c:
            issues.append(f"mold {prod} v{ver}: no conversation file"); continue
        # evidence may be inherited from earlier versions of the same product (change orders keep unsuperseded requirements)
        refs = {q["ref"] for (pp, vv), cc in convs.items() if pp == prod and vv <= ver for q in cc["qa"]}
        for r in json.loads(_q(db, "SELECT body FROM molds WHERE product_id=? AND version=?", (prod, ver))[0][0])["requirements"]:
            for e in r["evidence"]:
                if e.startswith("qa:") and e not in refs:
                    issues.append(f"mold {prod} v{ver}: {r['id']} cites {e} not in conversation")
            if not r["evidence"] and not r.get("default"):
                issues.append(f"mold {prod} v{ver}: {r['id']} has neither evidence nor default")
    for prod in {r[0] for r in _q(db, "SELECT product_id FROM stage_ledger")}:
        db_total = _q(db, "SELECT COALESCE(SUM(cost_usd),0) FROM stage_ledger WHERE product_id=?", (prod,))[0][0]
        f = Path(workdir, "ledger", f"{prod}.jsonl")
        if f.exists():
            file_total = sum(json.loads(l)["cost_usd"] for l in f.read_text().splitlines() if l.strip())
            if abs(file_total - db_total) > 1e-9:
                issues.append(f"ledger {prod}: file total {file_total} != database total {db_total}")
        stage_sum = sum(r[0] for r in _q(db, "SELECT SUM(cost_usd) FROM stage_ledger WHERE product_id=? GROUP BY stage", (prod,)))
        if abs(stage_sum - db_total) > 1e-9:
            issues.append(f"ledger {prod}: per-stage sums {stage_sum} != total {db_total}")
    known = {(p, v) for p, v in _q(db, "SELECT product_id,version FROM releases")}
    for rid, prod, ver, st in _q(db, "SELECT request_id,product_id,serving_version,status FROM delivery_events"):
        if st in ("handled",) and (prod, ver) not in known:
            issues.append(f"delivery {rid}: served by {ver} which has no release record")
    if budget and budget > 0:
        tot = _q(db, "SELECT COALESCE(SUM(cost_usd),0) FROM stage_ledger")[0][0]
        if tot > budget:
            issues.append(f"total cost {tot:.4f} exceeds budget {budget}")
    return issues


# ------------------------------------------------------------------ documents
def releases_md(db: Db, workdir: str, issues: list[str]) -> str:
    convs = _conversations(workdir)
    rows = []
    for prod, ver, sha, repo, ts, run in _q(db, "SELECT product_id,version,commit_sha,repo,created_at,simhours_run_id FROM releases ORDER BY created_at, rowid"):
        n = int(ver.lstrip("v"))
        vr = _q(db, "SELECT COUNT(*), COALESCE(SUM(passed),0) FROM verification_records WHERE product_id=? AND version=?", (prod, ver))[0]
        mu = _q(db, "SELECT COUNT(*), COALESCE(SUM(killed),0) FROM mutation_records WHERE product_id=? AND version=?", (prod, ver))[0]
        rows.append([prod, ver, f"`{sha}`", ts, run or "unknown", repo, f"mold v{n}: {convs.get((prod, n), {}).get('file', 'NO CONVERSATION')}",
                     f"{vr[1]}/{vr[0]} passed", f"{mu[1]}/{mu[0]} planted bugs caught" if mu[0] else "not run"])
    ch = _q(db, "SELECT o.order_id, json_extract(o.payload,'$.product_id'), o.state, o.updated_at FROM orders o WHERE o.kind='change' ORDER BY o.created_at, o.rowid")
    chrows = []
    for oid, prod, st, ts in ch:
        rel = _q(db, "SELECT version,commit_sha FROM releases WHERE product_id=? AND created_at<=? ORDER BY created_at DESC LIMIT 1", (prod, ts)) if st == "live" else []
        rep = bool(_q(db, "SELECT 1 FROM audit_events WHERE kind='change_reported_live' AND ref=?", (oid,)))
        chrows.append([oid, prod, st, rel[0][0] if rel else "-", f"`{rel[0][1]}`" if rel else "-", "yes" if rep else "no"])
    return (f"# RELEASES\n\n_Generated from the harness database at {datetime.now(timezone.utc).isoformat(timespec='seconds')}. Do not edit by hand._\n\n"
            "## Releases\n\n" + _table(["Product", "Version", "Commit", "Time (UTC)", "Sim Hours run", "Repository", "Mold + conversation", "Independent checks", "Mutation"], rows)
            + "\n## Change orders\n\n" + _table(["Order", "Product", "State", "Version", "Commit", "report_change_live called"], chrows)
            + "\n## Evidence validation\n\n" + ("OK: no inconsistencies found.\n" if not issues else "\n".join(f"- {i}" for i in issues) + "\n"))


def results_md(db: Db, workdir: str, issues: list[str]) -> str:
    tot_cost, tot_ms = _q(db, "SELECT COALESCE(SUM(cost_usd),0), COALESCE(SUM(duration_ms),0) FROM stage_ledger")[0]
    n_orders, n_live, n_failed = _q(db, "SELECT COUNT(*), COALESCE(SUM(state='live'),0), COALESCE(SUM(state='failed'),0) FROM orders")[0]
    failed_cost = _q(db, "SELECT COALESCE(SUM(cost_usd),0) FROM stage_ledger WHERE order_id IN (SELECT order_id FROM orders WHERE state='failed')")[0][0]
    deliveries = _q(db, "SELECT COUNT(DISTINCT request_id) FROM delivery_events")[0][0]
    events = _q(db, "SELECT COUNT(*) FROM delivery_events")[0][0]
    out = [f"# RESULTS\n\n_Generated from stage_ledger, orders, delivery_events and routing_changes at {datetime.now(timezone.utc).isoformat(timespec='seconds')}. "
           "Figures are sums of recorded rows. A row whose cost_basis is `placeholder` uses the harness price table for an unknown model "
           f"(default {15.0:g}/{75.0:g} USD per million input/output tokens) and is not a vendor invoice. "
           "A row whose cost_basis is `table` used a price configured for that model id. Token counts come from the provider response when it sent them._\n",
           "## Totals\n", _table(["Metric", "Value"], [
               ["Total model cost (USD)", f"{tot_cost:.6f}"], ["Total recorded stage time (s)", f"{tot_ms / 1000:.1f}"],
               ["Orders (live / failed / total)", f"{n_live} / {n_failed} / {n_orders}"], ["Cost of orders that failed (USD)", f"{failed_cost:.6f}"],
               ["Distinct delivery requests", deliveries], ["Delivery events incl. replays", events]])]

    rows = []
    for stage, n, cost, ms, fails in _q(db, "SELECT stage,COUNT(*),SUM(cost_usd),SUM(duration_ms),SUM(outcome IN (%s)) FROM stage_ledger GROUP BY stage ORDER BY MIN(id)" % ",".join("?" * len(FAILED)), FAILED):
        rows.append([stage, n, f"{cost:.6f}", f"{cost / n:.6f}", f"{ms / 1000:.2f}", f"{ms / n:.0f}", fails])
    out += ["\n## Cost and time per stage\n", _table(["Stage", "Executions", "Total cost USD", "Avg cost USD", "Total time s", "Avg time ms", "Failed/blocked"], rows)]

    rows = []
    for oid, kind, state, c, u, prod in _q(db, "SELECT order_id,kind,state,created_at,updated_at,json_extract(payload,'$.product_id') FROM orders ORDER BY created_at, rowid"):
        cost, ms = _q(db, "SELECT COALESCE(SUM(cost_usd),0), COALESCE(SUM(duration_ms),0) FROM stage_ledger WHERE order_id=?", (oid,))[0]
        wall = _secs(c, u)
        rows.append([oid, kind, state, f"{cost:.6f}", f"{ms / 1000:.1f}", f"{wall:.1f}" if wall is not None and state in ("live", "failed") else "n/a"])
    out += ["\n## Cost and time per order (each order yields one mold version)\n", _table(["Order", "Kind", "State", "Cost USD", "Stage time s", "Wall-clock s"], rows)]

    acc = _q(db, "SELECT order_id,created_at,updated_at FROM orders WHERE kind='change' AND state='live'")
    if acc:
        costs = [_q(db, "SELECT COALESCE(SUM(cost_usd),0) FROM stage_ledger WHERE order_id=?", (a[0],))[0][0] for a in acc]
        walls = [w for w in (_secs(a[1], a[2]) for a in acc) if w is not None]
        out += ["\n## Accepted changes\n", _table(["Metric", "Value"], [["Accepted change orders", len(acc)], ["Cost per accepted change (USD)", f"{sum(costs) / len(acc):.6f}"],
                ["Time per accepted change (s, submit -> live)", f"{sum(walls) / len(walls):.1f}" if walls else "n/a"]])]
    else:
        out += ["\n## Accepted changes\n\n_No change order has reached live._\n"]

    by = _q(db, "SELECT COALESCE(simhours_run_id,'unknown'),COALESCE(serving_version,'-'),status,COUNT(*),SUM(replayed) FROM delivery_events GROUP BY 1,2,3 ORDER BY 1,2,3")
    out += ["\n## Deliveries\n", _table(["Run", "Serving version", "Status", "Events", "of which replays"], [list(r) for r in by])]
    amort = f"{tot_cost / deliveries:.6f}" if deliveries else "n/a"
    out += [f"\nAmortised model cost per delivery = total model cost / distinct delivery requests = {amort} USD. "
            "The deliver path itself is deterministic and writes no ledger rows (no model call is recorded for any delivery).\n"]

    rc = _q(db, "SELECT created_at,route_index,previous_model,new_model,reason,cost_effect,time_effect,quality_impact FROM routing_changes ORDER BY id")
    out += ["\n## Routing changes\n", _table(["Time", "Route", "Previous", "New", "Reason", "Measured cost effect", "Measured time effect", "Quality impact"],
                                              [[r[0], r[1], r[2], r[3], r[4], r[5] if r[5] is not None else "not measured", r[6] if r[6] is not None else "not measured", r[7] or "not assessed"] for r in rc])]
    st = _q(db, "SELECT stage,COALESCE(model_label,''),COUNT(*),AVG(cost_usd),AVG(duration_ms),SUM(outcome IN (%s)) FROM stage_ledger WHERE model_label<>'' GROUP BY 1,2 ORDER BY 1,2" % ",".join("?" * len(FAILED)), FAILED)
    out += ["\n## Measured cost/time per stage and model label (basis for judging routing)\n",
            _table(["Stage", "Model label", "Calls", "Avg cost USD", "Avg time ms", "Failures"], [[r[0], r[1], r[2], f"{r[3]:.6f}", f"{r[4]:.0f}", r[5]] for r in st])]
    out += ["\n## Evidence validation\n", "OK: no inconsistencies found.\n" if not issues else "\n".join(f"- {i}" for i in issues) + "\n"]
    return "".join(out)


def write_deliveries(db: Db, out_dir: str) -> list[str]:
    d = Path(out_dir, "deliveries"); d.mkdir(parents=True, exist_ok=True)
    runs = [r[0] for r in _q(db, "SELECT DISTINCT COALESCE(simhours_run_id,'unknown-run') FROM delivery_events ORDER BY 1")]
    for f in d.glob("*.csv"):
        f.unlink()
    for run in runs:
        rows = _q(db, "SELECT request_id,product_id,COALESCE(serving_version,''),status,replayed,at FROM delivery_events WHERE COALESCE(simhours_run_id,'unknown-run')=? ORDER BY id", (run,))
        with open(d / f"{run}.csv", "w", newline="") as f:
            w = csv.writer(f); w.writerow(["request_id", "product_id", "serving_version", "status", "replayed", "time_utc"]); w.writerows(rows)
    idx = _table(["Run", "File", "Events", "Distinct requests"],
                 [[r, f"{r}.csv", *_q(db, "SELECT COUNT(*),COUNT(DISTINCT request_id) FROM delivery_events WHERE COALESCE(simhours_run_id,'unknown-run')=?", (r,))[0]] for r in runs])
    (d / "INDEX.md").write_text("# DELIVERIES\n\nOne CSV per Sim Hours run listing every delivery event (replays included). Generated from `delivery_events`.\n\n" + idx)
    return runs


def generate(db: Db, workdir: str, out_dir: str = ".", budget: float | None = None) -> list[str]:
    issues = validate(db, workdir, budget)
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    Path(out_dir, "RELEASES.md").write_text(releases_md(db, workdir, issues), encoding="utf-8")
    Path(out_dir, "RESULTS.md").write_text(results_md(db, workdir, issues), encoding="utf-8")
    write_deliveries(db, out_dir)
    return issues


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True); ap.add_argument("--workdir", required=True); ap.add_argument("--out", default="."); ap.add_argument("--budget", type=float)
    a = ap.parse_args()
    issues = generate(Db(a.db), a.workdir, a.out, a.budget)
    print("evidence generated;", "no issues" if not issues else f"{len(issues)} issue(s):\n- " + "\n- ".join(issues))
    raise SystemExit(1 if issues else 0)


if __name__ == "__main__":
    main()
