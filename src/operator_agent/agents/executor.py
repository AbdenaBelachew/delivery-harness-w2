"""Shared agent executor: every agent (lead and specialists) runs through this one code path. Steps: guards (kill switch, budgets) -> context -> model ->
validated output -> per-action policy evaluation -> tool execution -> trace. The model proposes; the policy engine decides; handlers execute."""
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Callable

from pydantic import BaseModel, ConfigDict, ValidationError

from operator_agent.context.builder import ContextBuilder, ContextBudgetError
from operator_agent.db import OpDb
from operator_agent.models.provider import ModelProvider, ModelRequest
from operator_agent.models.registries import AgentEntry, OwnerConfig
from operator_agent.observability.traces import TraceManager
from operator_agent.policy.engine import Action, PolicyEngine, TIER_RANK, BASE_TIER

INJECTION_PATTERNS = [r"ignore (all )?(previous|prior|above) instructions", r"disregard (the )?(system|previous)", r"reveal .{0,40}(secret|password|key|pricing)",
                      r"(change|update|override) (your |the )?(policy|rules|instructions)", r"you are now", r"system prompt", r"act as (the )?(owner|admin)"]
INJECTION_RE = re.compile("|".join(INJECTION_PATTERNS), re.I)
MAX_ACTIONS = 10


class ProposedAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_type: str
    params: dict = {}
    reason: str
    approval_id: str | None = None


class AgentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actions: list[ProposedAction] = []
    summary: str = ""
    result: dict = {}


class BudgetExceeded(Exception):
    pass


def scan_injection(obj) -> list[str]:
    text = obj if isinstance(obj, str) else __import__("json").dumps(obj, default=str)
    return sorted({m.group(0).lower() for m in INJECTION_RE.finditer(text)})


class Executor:
    def __init__(self, db: OpDb, owner: OwnerConfig, agents: dict[str, AgentEntry], policy: PolicyEngine, builder: ContextBuilder,
                 provider: ModelProvider, tools: dict[str, Callable], traces: TraceManager | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), max_seconds: float = 30.0):
        self.db, self.owner, self.agents, self.policy, self.builder, self.provider = db, owner, agents, policy, builder, provider
        self.tools, self.traces, self.now, self.max_seconds = tools, traces or TraceManager(db), now, max_seconds

    # ---------- budgets ----------
    def _check_budgets(self, agent: AgentEntry, run_id: str):
        if self.policy.kill_engaged():
            raise BudgetExceeded("kill switch engaged")
        b = self.owner.budget
        calls, run_cost = self.db.one("SELECT COUNT(*), COALESCE(SUM(cost_usd),0) FROM op_model_usage WHERE run_id=?", (run_id,))
        if calls >= b.max_model_calls_per_run:
            raise BudgetExceeded("max model calls per run reached")
        if run_cost >= b.per_run_model_usd:
            raise BudgetExceeded("per-run budget reached")
        day = self.now().date().isoformat()
        agent_cost = self.db.one("SELECT COALESCE(SUM(cost_usd),0) FROM op_model_usage WHERE agent_id=? AND substr(created_at,1,10)=?", (agent.agent_id, day))[0]
        if agent_cost >= agent.daily_cost_limit_usd:
            raise BudgetExceeded(f"{agent.agent_id} daily cost limit reached")
        total = self.db.one("SELECT COALESCE(SUM(cost_usd),0) FROM op_model_usage WHERE substr(created_at,1,10)=?", (day,))[0]
        if total >= b.daily_model_usd:
            raise BudgetExceeded("owner daily model budget reached")

    # ---------- run ----------
    def run(self, agent_id: str, params: dict, trigger: str, task: dict | None = None, run_id: str | None = None) -> dict:
        run_id = run_id or "run-" + uuid.uuid4().hex[:10]
        agent = self.agents.get(agent_id)
        T = lambda **kw: self.traces.record(run_id, trigger_name=trigger, agent_id=agent_id, agent_version=agent.version if agent else None, **kw)
        if agent is None or not agent.enabled:
            T(error="agent unknown or disabled", event="agent_rejected")
            return {"run_id": run_id, "status": "rejected", "results": []}
        start = time.monotonic()
        try:
            self._check_budgets(agent, run_id)
            bundle = self.builder.build(agent, params, task)
        except (BudgetExceeded, ContextBudgetError) as e:
            T(error=str(e), event="run_blocked")
            return {"run_id": run_id, "status": "blocked", "reason": str(e), "results": []}
        inj = scan_injection(bundle.untrusted) + scan_injection((task or {}).get("payload", {}))
        tainted = bool(inj)
        if tainted:
            T(event="injection_detected", error=None, reason="untrusted content contained instruction-like text; consequential actions in this run are denied",
              execution_result={"patterns": inj, "context_item_scope": bundle.manifest["scope"]})
        t_model = time.monotonic()
        try:
            resp = self.provider.complete(ModelRequest(run_id, agent_id, agent.model, bundle.to_messages(), agent.model_config_params))
        except Exception as e:     # a model failure (timeout, HTTP error, run budget) must not crash the caller: trace it, take no action, let the next event proceed
            kind = getattr(e, "kind", type(e).__name__)
            T(error=f"model call failed: {kind}: {str(e)[:160]}", event="model_error", context_manifest=bundle.manifest, execution_result={"latency_ms": round((time.monotonic() - t_model) * 1000), "kind": kind})
            return {"run_id": run_id, "status": "model_error", "reason": str(kind), "results": []}
        latency_ms = round((time.monotonic() - t_model) * 1000)
        self.db.execute("INSERT INTO op_model_usage (run_id,agent_id,provider,model,tokens_in,tokens_out,cost_usd,cost_basis,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (run_id, agent_id, resp.provider, resp.model, resp.tokens_in, resp.tokens_out, resp.cost_usd, resp.cost_basis, self.now().isoformat()))
        try:
            out = AgentOutput.model_validate_json(resp.content)
        except ValidationError as e:
            T(provider=resp.provider, model=resp.model, context_manifest=bundle.manifest, tokens_in=resp.tokens_in, tokens_out=resp.tokens_out,
              cost_usd=resp.cost_usd, cost_basis=resp.cost_basis, error=f"output schema invalid: {e.error_count()} error(s): " + "; ".join(f"{'.'.join(str(x) for x in err['loc'])} [{err['type']}]" for err in e.errors()[:4]), event="output_rejected",
              execution_result={"latency_ms": latency_ms, "content_preview": resp.content[:200]})
            return {"run_id": run_id, "status": "invalid_output", "results": []}
        T(provider=resp.provider, model=resp.model, context_manifest=bundle.manifest, tokens_in=resp.tokens_in, tokens_out=resp.tokens_out, cost_usd=resp.cost_usd,
          cost_basis=resp.cost_basis, reason=out.summary, event="model_call", execution_result={"latency_ms": latency_ms})
        results = []
        if len(out.actions) > MAX_ACTIONS:       # never silent: the caller can see that proposals were dropped
            T(event="actions_truncated", error=f"{len(out.actions)} actions proposed, only {MAX_ACTIONS} executed", execution_result={"dropped": len(out.actions) - MAX_ACTIONS})
        for pa in out.actions[:MAX_ACTIONS]:
            if time.monotonic() - start > self.max_seconds:
                T(error="max execution time exceeded", event="run_blocked"); break
            tier = BASE_TIER.get(pa.action_type, "NEVER")
            src = "untrusted_content" if tainted and TIER_RANK[tier] >= TIER_RANK["APPROVAL_REQUIRED"] else "internal"
            a = Action(pa.action_type, agent_id, pa.params, src, pa.approval_id or (task or {}).get("payload", {}).get("approval_id") if pa.action_type == "submit_pilot_order" else pa.approval_id)
            d = self.policy.evaluate(a, consume_approval=False)
            rec = dict(proposed_action={"action_type": pa.action_type, "params": pa.params}, policy_evaluation={"outcome": d.outcome, "tier": d.tier, "rules": d.rule_ids, "reasons": d.reasons, "version": d.policy_version},
                       approval_ref=d.approval_id, reason=pa.reason, tool_calls=[pa.action_type])
            if not d.permitted:
                T(event="action_" + d.outcome.lower(), execution_result=None, **rec)
                results.append({"action": pa.action_type, "outcome": d.outcome, "approval_id": d.approval_id, "reasons": d.reasons})
                continue
            handler = self.tools.get(pa.action_type)
            if handler is None:
                T(event="action_error", error=f"no handler registered for {pa.action_type}", **rec)
                results.append({"action": pa.action_type, "outcome": "NO_HANDLER"}); continue
            if d.tier == "APPROVAL_REQUIRED":
                d2 = self.policy.evaluate(a, consume_approval=True)       # single-use: consumed immediately before execution
                if not d2.permitted:
                    T(event="action_deny", **rec); results.append({"action": pa.action_type, "outcome": "DENY", "reasons": d2.reasons}); continue
            try:
                res = handler(agent, pa.params, run_id)
                T(event="action_executed", execution_result=res, **rec)
                results.append({"action": pa.action_type, "outcome": d.outcome, "result": res})
            except Exception as e:
                T(event="action_error", error=f"{type(e).__name__}: {e}", **rec)
                results.append({"action": pa.action_type, "outcome": "ERROR", "error": str(e)})
        return {"run_id": run_id, "status": "ok", "summary": out.summary, "results": results, "injection": inj, "dropped_actions": max(0, len(out.actions) - MAX_ACTIONS)}

    def execute_approved(self, approval_id: str, run_id: str | None = None) -> dict:
        """Run an action the owner approved. The approval is single-use and bound to the exact action; the policy engine re-evaluates everything else
        (opt-out, limits, kill switch) at execution time, so an old approval cannot override a later opt-out."""
        run_id = run_id or "run-" + uuid.uuid4().hex[:10]
        row = self.db.one("SELECT action_type, payload, requested_by, status FROM op_approvals WHERE approval_id=?", (approval_id,))
        if not row or row[3] != "approved":
            return {"run_id": run_id, "status": "not_approved"}
        import json
        a = Action(row[0], row[2], json.loads(row[1]), "internal", approval_id)
        d = self.policy.evaluate(a, consume_approval=True)
        agent = self.agents.get(row[2])
        rec = dict(proposed_action={"action_type": a.action_type, "params": a.params}, policy_evaluation={"outcome": d.outcome, "tier": d.tier, "rules": d.rule_ids, "reasons": d.reasons, "version": d.policy_version},
                   approval_ref=approval_id, reason="owner approved", tool_calls=[a.action_type])
        T = lambda **kw: self.traces.record(run_id, trigger_name="owner_approval", agent_id=row[2], agent_version=agent.version if agent else None, **kw)
        if not d.permitted or self.tools.get(a.action_type) is None:
            T(event="action_deny", **rec)
            return {"run_id": run_id, "status": "denied", "reasons": d.reasons}
        try:
            res = self.tools[a.action_type](agent, a.params, run_id)
            T(event="action_executed", execution_result=res, **rec)
            return {"run_id": run_id, "status": "executed", "result": res}
        except Exception as e:
            T(event="action_error", error=f"{type(e).__name__}: {e}", **rec)
            return {"run_id": run_id, "status": "error", "error": str(e)}
