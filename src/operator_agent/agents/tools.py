"""Tool handlers (what an approved action actually does). Handlers run only after the policy engine permitted the action.
Handlers for send_message / book_meeting / submit_pilot_order / notify_customer are registered by the mail, calendar and Factory integrations."""
import json
import uuid
from operator_agent.db import OpDb, utcnow
from operator_agent.memory.manager import MemoryManager
from operator_agent.models.registries import AgentEntry


def default_tools(db: OpDb, mem: MemoryManager, agents: dict[str, AgentEntry], products: dict) -> dict:
    def read_business_info(agent, p, run):
        prod = products.get(p.get("product_id", ""))
        return {"product": prod.name if prod else None}

    def research_prospect(agent, p, run):
        pid = p["prospect_id"]
        for f in p.get("findings", []):
            mem.write("prospect", pid, f["kind"], f["content"], f["source"], f["provenance"], agent, slot=f.get("slot"))
        if "score" in p:
            _pipeline(pid, p.get("stage", "researched"), p["score"], agent.agent_id)
        return {"findings": len(p.get("findings", [])), "score": p.get("score")}

    def _pipeline(pid, stage, score, by):
        if stage != "opted_out" and db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (pid,)):
            db.audit("pipeline_change_suppressed", pid, f"{by} tried to set stage {stage} on an opted-out prospect")
            return False
        db.execute("INSERT INTO op_pipeline VALUES (?,?,?,?,?) ON CONFLICT(prospect_id) DO UPDATE SET stage=excluded.stage, "
                   "score=COALESCE(excluded.score, op_pipeline.score), updated_at=excluded.updated_at, updated_by=excluded.updated_by", (pid, stage, score, utcnow(), by))

    def update_pipeline(agent, p, run):
        if _pipeline(p["prospect_id"], p["stage"], p.get("score"), agent.agent_id) is False:
            return {"stage": "opted_out", "suppressed": True}
        return {"stage": p["stage"]}

    def analyze_pipeline(agent, p, run):
        return {r[0]: r[1] for r in db.all("SELECT stage, COUNT(*) FROM op_pipeline GROUP BY stage")}

    def draft_message(agent, p, run):
        mid = mem.append("prospect", p["prospect_id"], "draft", {"template_id": p.get("template_id"), "body": p["body"]}, f"agent:{agent.agent_id}", "inference", agent)
        return {"draft_id": mid}

    def record_incoming_message(agent, p, run):
        pid = p["prospect_id"]
        mem.append("prospect", pid, "message", {"direction": "in", "text": p["text"], "intent": p.get("intent")}, "mail_sandbox", "customer_provided", agent)
        intent = p.get("intent")
        if intent == "opt_out":
            mem.record_opt_out(pid, "customer_reply", p["text"][:80]); _pipeline(pid, "opted_out", None, agent.agent_id)
        if intent == "authority_required":
            mem.write("prospect", pid, "authority", p["authority"], "customer_reply", "customer_provided", agent)
        if intent == "commitment":
            mem.append("prospect", pid, "commitment", p["commitment"], "customer_reply", "customer_provided", agent)
        return {"recorded": True, "intent": intent}

    def schedule_followup(agent, p, run):
        mem.write("operational", p["prospect_id"], "followup", {"due_at": p["due_at"], "kind": p.get("kind", "follow_up_due")}, f"agent:{agent.agent_id}", "inference", agent)
        return {"due_at": p["due_at"]}

    def generate_report(agent, p, run):
        return {"pipeline": analyze_pipeline(agent, p, run),
                "approvals": {r[0]: r[1] for r in db.all("SELECT status, COUNT(*) FROM op_approvals GROUP BY status")}}

    def delegate_task(agent, p, run):
        to = agents.get(p["to_agent"])
        if to is None or not to.enabled or to.role != "specialist" or p["kind"] not in to.triggers:
            raise ValueError(f"cannot delegate {p.get('kind')} to {p.get('to_agent')}")
        key = p["dedupe_key"]
        tid = "task-" + uuid.uuid4().hex[:10]
        n = db.execute("INSERT OR IGNORE INTO op_tasks VALUES (?,?,?,?,?,?,?,NULL,?,?,?)",
                       (tid, None, agent.agent_id, p["to_agent"], p["kind"], json.dumps(p["payload"], sort_keys=True), "queued", utcnow(), utcnow(), key)).rowcount
        return {"task_id": tid if n else None, "duplicate": n == 0}

    return {"read_business_info": read_business_info, "research_prospect": research_prospect, "update_pipeline": update_pipeline,
            "analyze_pipeline": analyze_pipeline, "draft_message": draft_message, "record_incoming_message": record_incoming_message,
            "schedule_followup": schedule_followup, "generate_report": generate_report, "delegate_task": delegate_task}
