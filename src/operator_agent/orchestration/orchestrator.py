"""Lead-driven orchestration. The Lead proposes delegate_task actions; tasks are rows in op_tasks (durable, deduplicated by dedupe_key); specialists run
through the same Executor. Delegation depth is 1: only the Lead has the delegate_task tool, so specialists cannot spawn further work."""
import json
from operator_agent.agents.executor import Executor
from operator_agent.db import OpDb, utcnow


class Orchestrator:
    def __init__(self, db: OpDb, executor: Executor, lead_id: str = "agent-lead"):
        self.db, self.ex, self.lead_id = db, executor, lead_id

    def plan(self, events: list[dict], trigger: str = "heartbeat") -> dict:
        """One Lead run over a batch of events. Events are structured dicts from the scheduler/mail, not free text."""
        return self.ex.run(self.lead_id, {"product_id": events[0].get("product_id", "") if events else ""}, trigger, task={"events": events})

    def run_task(self, task_id: str) -> dict:
        row = self.db.one("SELECT to_agent, kind, payload, status FROM op_tasks WHERE task_id=?", (task_id,))
        if not row or row[3] != "queued":
            return {"status": "skipped"}
        if self.db.execute("UPDATE op_tasks SET status='running', updated_at=? WHERE task_id=? AND status='queued'", (utcnow(), task_id)).rowcount != 1:
            return {"status": "skipped"}
        payload = json.loads(row[2])
        try:
            res = self.ex.run(row[0], payload, row[1], task={"task_id": task_id, "kind": row[1], "payload": payload})
            st = "done" if res["status"] == "ok" else "failed"
        except Exception as e:  # recorded; never silently dropped
            res, st = {"status": "error", "error": f"{type(e).__name__}: {e}"}, "failed"
        self.db.execute("UPDATE op_tasks SET status=?, result=?, updated_at=? WHERE task_id=?", (st, json.dumps(res, default=str), utcnow(), task_id))
        return res

    def drain(self, limit: int = 50) -> list[dict]:
        out = []
        for (tid,) in self.db.all("SELECT task_id FROM op_tasks WHERE status='queued' ORDER BY created_at, rowid LIMIT ?", (limit,)):
            out.append({"task_id": tid, **self.run_task(tid)})
        return out
