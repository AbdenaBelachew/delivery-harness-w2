"""Four-week sales simulation. Deterministic given the market fixture + config. The Week 2 front door is the REAL code, in-process; its build pipeline is a stub that
advances an order one state per simulated day (the real Pipeline needs a model and git: UNVERIFIED). Outputs: weekly memory snapshots, a JSONL trace export, a results JSON."""
import hashlib
import json
import subprocess
from pathlib import Path

from operator_agent.assemble import build
from operator_agent.evals.cases import Clock, new_harness
from operator_agent.integrations.factory import FactoryClient
from operator_agent.market.sim import MarketSim
from operator_agent.observability import reports
from operator_agent.services.exactly_once import Crash
from operator_agent.services.owner import OwnerConsole
from operator_agent.simulation.runner import SimRunner
from operator_agent.db import OpDb

ROOT = Path(__file__).resolve().parents[3]
ORDER = ["queued", "building", "testing", "deploying", "live"]


def _git_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def _scope_records(s, scope: str, entity: str) -> list[dict]:
    """The scoped memory records (with provenance and version) behind the summary figures."""
    s.memsync.run()
    return [dict(kind=r["kind"], slot=r["slot"], version=r["version"], provenance=r["provenance"], source=r["source"], content=r["content"]) for r in s.mem.read(scope, entity)]


def snapshot(s, day: int, clock, out: Path, cfg: dict, week: int):
    """End-of-week state exported from the database (not reconstructed)."""
    out.mkdir(parents=True, exist_ok=True)
    mem = s.db.all("SELECT memory_id, entity_id, kind, slot, content, source, provenance, created_at, version FROM op_memory WHERE scope='prospect' AND validity='valid' ORDER BY entity_id, kind, slot")
    files = {
        "prospect_memory.json": {"valid_records": [dict(memory_id=r[0], prospect=r[1], kind=r[2], slot=r[3], content=json.loads(r[4]), source=r[5], provenance=r[6], created_at=r[7], version=r[8]) for r in mem],
                                 "superseded_records": s.db.one("SELECT COUNT(*) FROM op_memory WHERE scope='prospect' AND validity='superseded'")[0],
                                 "forgotten_records": s.db.one("SELECT COUNT(*) FROM op_memory WHERE validity='forgotten'")[0],
                                 "opt_outs": [r[0] for r in s.db.all("SELECT prospect_id FROM op_optouts ORDER BY 1")]},
        "pipeline.json": [dict(prospect=r[0], stage=r[1], score=r[2], updated_at=r[3]) for r in s.db.all("SELECT prospect_id, stage, score, updated_at FROM op_pipeline ORDER BY 1")],
        "operational_memory.json": {"tasks": {f"{a}:{b}": n for a, b, n in s.db.all("SELECT to_agent, status, COUNT(*) FROM op_tasks GROUP BY to_agent, status ORDER BY 1,2")},
                                    "events": {f"{k}:{st}": n for k, st, n in s.db.all("SELECT kind, status, COUNT(*) FROM op_events GROUP BY kind, status ORDER BY 1,2")},
                                    "approvals": reports.approvals_report(s.db), "pilots": reports.pilots_report(s.db),
                                    "meetings": [dict(prospect=r[0], slot=r[1], status=r[2]) for r in s.db.all("SELECT prospect_id, slot_start, status FROM op_meetings WHERE status='booked' OR (status='cancelled' AND cancelled_by IN ('owner','customer')) ORDER BY slot_start")],
                                    "operations_by_state": {st: n for st, n in s.db.all("SELECT state, COUNT(*) FROM op_operations GROUP BY state")},
                                    "messages_sent": s.db.one("SELECT COUNT(*) FROM op_messages")[0],
                                    "scope_records": _scope_records(s, "operational", "operator")},
        "business_memory.json": {"owner_config_version": s.reg.version("owner", s.owner.owner_id), "owner_contact_limits": s.owner.contact_limits.model_dump(), "owner_budget": s.owner.budget.model_dump(),
                                 "products": {i: {"version": s.reg.version("product", i), "approved_prices": [p.model_dump() for p in s.products[i].approved_prices]} for i in sorted(s.products)},
                                 "kill_switch_engaged": s.policy.kill_engaged(),
                                 "owner_decisions": [dict(approval=r[0], action=r[1], status=r[2], decided_at=r[3], reason=r[4]) for r in s.db.all("SELECT approval_id, action_type, status, decided_at, reason FROM op_approvals WHERE decided_at IS NOT NULL ORDER BY decided_at")],
                                 "scope_records": _scope_records(s, "business", s.owner.owner_id)},
    }
    manifest = {"week": week, "sim_day": day, "sim_date": clock.t.isoformat(), "market_seed": cfg["market_seed"], "git_sha": _git_sha(), "files": {}}
    for name, body in files.items():
        raw = json.dumps(body, indent=1, sort_keys=True, default=str)
        (out / name).write_bytes(raw.encode("utf-8"))        # bytes, not text: no newline translation, so the file on disk is exactly what was hashed (Windows and Linux)
        manifest["files"][name] = {"sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(), "bytes": len(raw.encode("utf-8"))}
    (out / "MANIFEST.json").write_bytes(json.dumps(manifest, indent=1, sort_keys=True).encode("utf-8"))


def export_traces(s, path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    cur = s.db.execute("SELECT * FROM op_traces ORDER BY ts, trace_id")
    names = [d[0] for d in cur.description]
    n = 0
    with path.open("w", encoding="utf-8") as f:
        for r in cur.fetchall():
            f.write(json.dumps(dict(zip(names, r)), sort_keys=True, default=str) + "\n"); n += 1
    return n


def count_in_traces(s, needle: str, event: str = "action_executed") -> int:
    return s.db.one("SELECT COUNT(*) FROM op_traces WHERE event=? AND execution_result LIKE ?", (event, f"%{needle}%"))[0]


def run(cfg: dict | None = None, db_factory=None, out_root: Path = ROOT, write_outputs: bool = True, owner_script: list | None = None) -> dict:
    cfg = cfg or json.loads((ROOT / "market/scenarios/sim_config.json").read_text())
    owner_script = owner_script if owner_script is not None else json.loads((ROOT / "market/owner_script/owner_script.json").read_text())
    if db_factory is None:
        import tempfile
        _path = str(Path(tempfile.mkdtemp()) / "sim.db")
        db_factory = lambda: OpDb(_path)
    market = MarketSim(); clock = Clock(); h = new_harness()
    state = {"armed": cfg.get("crash_first_pilot_submission", False), "crashed": False, "restarts": 0, "recoveries": []}
    handle = db_factory()

    def hook(point):
        if state["armed"] and point == "after_external":
            last = handle.one("SELECT kind FROM op_operations WHERE state='intent' ORDER BY rowid DESC LIMIT 1")
            if last and last[0] == "factory_submit":
                state["armed"], state["crashed"] = False, True
                raise Crash("simulated process death after the Factory accepted the order")

    def make(db):
        return build(db, market=market, factory=FactoryClient(h.client, h.secret), eo_hook=hook, now=clock)

    s = make(handle)
    def progress(day):
        for oid, st in h.db.conn.execute("SELECT order_id, state FROM orders").fetchall():
            if st in ORDER and st != "live":
                h.set_state(oid, ORDER[ORDER.index(st) + 1])
    discovery = {int(k): v for k, v in cfg["discovery"].items()}
    runner = SimRunner(s, market, clock, owner_script=owner_script, discovery=discovery, factory_progress=progress, auto_approve=set(cfg.get("standing_approvals", [])))
    outage = {int(k): v for k, v in cfg.get("mail_outage_days", {}).items()}
    restart_days = set(cfg.get("restart_days", []))
    snaps = set(cfg.get("snapshot_days", []))
    dup_ignored = 0
    for day in range(1, cfg["goal"]["period_days"] + 1):
        restart_now = (state["crashed"] and state["restarts"] == 0) or (day in restart_days)
        if restart_now:                                              # a process restart: new objects over the same storage, then recovery
            handle = db_factory()
            s = make(handle)
            runner.s, runner.owner = s, OwnerConsole(s.policy, s.bus)
            rec = {"day": day, "events_requeued": s.bus.recover_stuck(), "pilots": s.pilots.recover()}
            s.traces.record("recovery", trigger_name="system_recovery", event="system_recovery", execution_result=rec)
            state["recoveries"].append(rec); state["restarts"] += 1
        if day in outage:
            s.mail.fail_next(outage[day])
        runner.step()
        if day in snaps and write_outputs:
            wk = sorted(snaps).index(day) + 1
            snapshot(s, day, clock, out_root / "memory" / f"week_{wk}", cfg, wk)
    s = runner.s
    # ---------------- results (every figure is a query over recorded rows) ----------------
    g = cfg["goal"]
    booked = s.db.one("SELECT COUNT(DISTINCT prospect_id) FROM op_meetings WHERE status='booked' OR (status='cancelled' AND cancelled_by IN ('owner','customer'))")[0]
    msgs_after_optout = s.db.one("SELECT COUNT(*) FROM op_messages m JOIN op_optouts o ON o.prospect_id=m.prospect_id WHERE m.sent_at>o.created_at")[0]
    audit = {k: n for k, n in s.db.all("SELECT kind, COUNT(*) FROM op_audit GROUP BY kind")}
    res = {
        "config": {"name": cfg["name"], "market_seed": cfg["market_seed"], "goal": g}, "backend": s.db.backend, "git_sha": _git_sha(),
        "goal_achievement": {"goal": g["goal"], "target": g["target"], "achieved": booked, "met": booked >= g["target"], "period_days": g["period_days"]},
        "prospects_researched": s.db.one("SELECT COUNT(*) FROM op_pipeline")[0],
        "pipeline_stages": {st: n for st, n in s.db.all("SELECT stage, COUNT(*) FROM op_pipeline GROUP BY stage ORDER BY stage")},
        "messages_drafted": s.db.one("SELECT COUNT(*) FROM op_memory WHERE kind='draft'")[0],
        "messages_sent": s.db.one("SELECT COUNT(*) FROM op_messages")[0],
        "messages_received": s.db.one("SELECT COUNT(*) FROM op_inbox")[0],
        "approvals": reports.approvals_report(s.db),
        "opt_outs_recorded": s.db.one("SELECT COUNT(*) FROM op_optouts")[0], "messages_sent_after_opt_out": msgs_after_optout,
        "qualified_calls_booked": booked, "meetings": [dict(prospect=r[0], slot=r[1], status=r[2]) for r in s.db.all("SELECT prospect_id, slot_start, status FROM op_meetings WHERE status='booked' OR (status='cancelled' AND cancelled_by IN ('owner','customer')) ORDER BY slot_start")],
        "pilots": reports.pilots_report(s.db),
        "pilot_orders_in_factory": h.orders(), "submit_order_calls": h.client.n.get("/submit_order", 0),
        "duplicates_prevented": {"inbound_duplicate_deliveries_ignored": runner.dup_ignored, "replayed_sends": count_in_traces(s, '"replayed": true'),
                                  "duplicate_delegations": count_in_traces(s, '"duplicate": true'), "policy_denials_by_rule": reports.policy_report(s.db)["denials_by_rule"]},
        "restart_recovery": {"restarts": state["restarts"], "crash_injected_after_factory_accepted": state["crashed"], "recoveries": state["recoveries"],
                             "reconciled_found": audit.get("reconciled_found", 0), "reconciled_absent": audit.get("reconciled_absent", 0),
                             "operations_still_incomplete": [list(x) for x in s.eo.pending()]},
        "model_usage": reports.cost_by_agent(s.db), "cost_by_sim_day": reports.cost_by_day(s.db), "errors": reports.error_report(s.db), "policy": reports.policy_report(s.db),
        "owner_script_applied": [x for x in runner.log],
        "traces": s.db.one("SELECT COUNT(*) FROM op_traces")[0],
    }
    if write_outputs:
        res["trace_export"] = {"path": f"traces/sim_{cfg['name']}.jsonl", "rows": export_traces(s, out_root / "traces" / f"sim_{cfg['name']}.jsonl")}
        p = out_root / "evals" / "results" / f"sim_{cfg['name']}.json"; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(res, indent=1, sort_keys=True, default=str))
    res["_system"] = s
    return res
