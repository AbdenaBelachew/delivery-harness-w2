"""Business and operational memory as scoped, versioned records with provenance.

Prospect memory is written by agents while they work. Business and operational memory describe the operator itself, so they are DERIVED from authoritative
sources and written through the same MemoryManager (scope, slot, provenance, version history, restart-safe):
- business: owner registry (goals, rules, limits, owner feedback), product registry (prices, approved claims), and measured sales performance;
- operational: execution history, failures, retries, tool usage and service availability computed from traces, tasks, events, policy evaluations and messages.
Content never contains timestamps, so an unchanged fact does not create a new version (MemoryManager.write returns the existing record)."""
import json
from collections import Counter

from operator_agent.db import OpDb
from operator_agent.memory.manager import MemoryManager

OPERATIONAL_ENTITY = "operator"


class MemorySync:
    def __init__(self, db: OpDb, mem: MemoryManager, owner, products: dict, reg):
        self.db, self.mem, self.owner, self.products, self.reg = db, mem, owner, products, reg

    def run(self) -> dict:
        return {"business": self.sync_business(), "operational": self.sync_operational()}

    # ---------------- business ----------------
    def _w(self, scope, entity, kind, slot, content, source, provenance):
        return self.mem.write(scope, entity, kind, content, source, provenance, None, slot=slot)

    def sync_business(self) -> int:
        o, oid = self.owner, self.owner.owner_id
        ov = self.reg.version("owner", oid)
        src = f"registry:owner:{oid}@v{ov}"
        n = 0
        for slot, kind, content in (
            ("goals", "goal", [g.model_dump() for g in o.goals]),
            ("business_rules", "rule", {"rules": o.business_rules, "contact_limits": o.contact_limits.model_dump(), "budget": o.budget.model_dump(),
                                        "approved_templates": o.approved_templates, "approval_permissions": o.approval_permissions.model_dump() if hasattr(o.approval_permissions, "model_dump") else o.approval_permissions}),
        ):
            self._w("business", oid, kind, slot, content, src, "known_fact"); n += 1
        for pid, p in sorted(self.products.items()):
            pv = self.reg.version("product", pid)
            psrc = f"registry:product:{pid}@v{pv}"
            self._w("business", oid, "pricing", pid, {"approved_prices": [x.model_dump() for x in p.approved_prices], "max_discount_pct": p.max_discount_pct}, psrc, "known_fact")
            self._w("business", oid, "claim", pid, {"claims": [{"id": c.capability_id, "statement": c.statement, "evidence": list(c.evidence)} for c in p.capabilities],
                                                     "unsupported": list(p.unsupported_capabilities), "limitations": list(p.known_limitations)}, psrc, "known_fact")
            n += 2
        self._w("business", oid, "feedback", "owner_feedback", self._owner_feedback(), "table:op_approvals", "known_fact")
        self._w("business", oid, "performance", "sales_performance", self._performance(), "table:op_pipeline,op_messages,op_inbox,op_meetings,op_pilots", "verified_evidence")
        return n + 2

    def _owner_feedback(self) -> dict:
        rows = self.db.all("SELECT approval_id, action_type, status, reason FROM op_approvals WHERE decided_at IS NOT NULL ORDER BY decided_at, approval_id")
        return {"decisions": [{"approval": a, "action": t, "status": st, "reason": r} for a, t, st, r in rows],
                "approved": sum(1 for r in rows if r[2] in ("approved", "consumed")), "rejected": sum(1 for r in rows if r[2] == "rejected")}

    def _performance(self) -> dict:
        one = lambda q: self.db.one(q)[0]
        stages = {s: n for s, n in self.db.all("SELECT stage, COUNT(*) FROM op_pipeline GROUP BY stage ORDER BY stage")}
        researched = one("SELECT COUNT(*) FROM op_pipeline")
        contacted = one("SELECT COUNT(DISTINCT prospect_id) FROM op_messages WHERE status!='failed' AND template_id IN ('tpl-intro-v1','tpl-followup-v1')")
        replied = one("SELECT COUNT(DISTINCT prospect_id) FROM op_inbox")
        meetings = one("SELECT COUNT(*) FROM op_meetings WHERE status='booked'")
        pilots = one("SELECT COUNT(*) FROM op_pilots")
        ratio = lambda a, b: round(a / b, 4) if b else None
        return {"prospects_in_pipeline": researched, "contacted": contacted, "replied": replied, "meetings_booked": meetings, "pilot_orders": pilots, "stages": stages,
                "conversion": {"contacted_per_prospect": ratio(contacted, researched), "replied_per_contacted": ratio(replied, contacted),
                               "meetings_per_contacted": ratio(meetings, contacted), "pilots_per_contacted": ratio(pilots, contacted)}}

    # ---------------- operational ----------------
    def sync_operational(self) -> int:
        e, n = OPERATIONAL_ENTITY, 0
        runs = {a: c for a, c in self.db.all("SELECT agent_id, COUNT(*) FROM op_traces WHERE event='model_call' GROUP BY agent_id ORDER BY agent_id")}
        errs = {a: c for a, c in self.db.all("SELECT agent_id, COUNT(*) FROM op_traces WHERE error IS NOT NULL GROUP BY agent_id ORDER BY agent_id")}
        tasks: dict = {}
        for a, st, c in self.db.all("SELECT to_agent, status, COUNT(*) FROM op_tasks GROUP BY to_agent, status ORDER BY to_agent, status"):
            tasks.setdefault(a, {})[st] = c
        for a in sorted(set(runs) | set(errs) | set(tasks)):
            self._w("operational", e, "agent_execution", a, {"model_calls": runs.get(a, 0), "errors": errs.get(a, 0), "tasks": tasks.get(a, {})}, "table:op_traces,op_tasks", "verified_evidence"); n += 1
        usage = [{"action": a, "outcome": o, "count": c} for a, o, c in self.db.all("SELECT action_type, outcome, COUNT(*) FROM op_policy_evals GROUP BY action_type, outcome ORDER BY action_type, outcome")]
        self._w("operational", e, "tool_usage", "tools", usage, "table:op_policy_evals", "verified_evidence")
        errors = Counter()
        for (msg,) in self.db.all("SELECT error FROM op_traces WHERE error IS NOT NULL"):
            errors[str(msg).split(":")[0][:60] + ": " + str(msg).split(":", 1)[-1].strip()[:60]] += 1
        self._w("operational", e, "failure", "failures", dict(sorted(errors.items())), "table:op_traces", "verified_evidence")
        retries = {"events_retried": self.db.one("SELECT COUNT(*) FROM op_events WHERE event_id LIKE '%retry%'")[0],
                   "operations_failed": self.db.one("SELECT COUNT(*) FROM op_operations WHERE state='failed'")[0],
                   "operations_unknown": self.db.one("SELECT COUNT(*) FROM op_operations WHERE state='unknown'")[0]}
        self._w("operational", e, "retry", "retries", retries, "table:op_events,op_operations", "verified_evidence")
        sent = self.db.one("SELECT COUNT(*) FROM op_messages WHERE status!='failed'")[0]
        outages = self.db.one("SELECT COUNT(*) FROM op_traces WHERE error LIKE '%outage%'")[0]
        self._w("operational", e, "service", "mail", {"messages_sent": sent, "send_errors_seen": outages, "available": outages == 0}, "table:op_messages,op_traces", "verified_evidence")
        factory = self.db.one("SELECT COUNT(*) FROM op_pilots")[0]
        self._w("operational", e, "service", "factory", {"pilot_orders": factory, "operations_failed": retries["operations_failed"], "operations_unknown": retries["operations_unknown"]}, "table:op_pilots,op_operations", "verified_evidence")
        lessons = []
        if outages:
            lessons.append(f"{outages} mail send error(s) occurred: failed outreach, follow-up and reply sends are retried, bounded; a failed send never counts as sent")
        if self.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='kill_switch'")[0]:
            lessons.append("the kill switch was used: approvals that arrive while it is engaged are deferred, not dropped")
        self._w("operational", e, "lesson", "lessons", lessons, "derived:observed counts", "inference")
        return n + 6
