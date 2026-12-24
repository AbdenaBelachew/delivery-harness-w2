"""Lead-driven orchestration. The Lead proposes delegate_task actions; tasks are rows in op_tasks (durable, deduplicated by dedupe_key); specialists run
through the same Executor. Delegation depth is 1: only the Lead has the delegate_task tool, so specialists cannot spawn further work."""
import json
import uuid
from operator_agent.agents.executor import Executor
from operator_agent.db import OpDb, utcnow


# Specialist tasks whose failure would lose a customer's message, request or prospect: the heartbeat recovers them (scheduler/events.py).
RETRYABLE_TASKS = {("agent-conversation", "customer_reply"), ("agent-sales", "sales_review"), ("agent-research", "new_prospect")}
NOT_DONE = ("DENY", "NO_HANDLER")


def all_denied(res: dict) -> bool:
    """True when the run proposed actions and EVERY one was denied (or had no handler): nothing was done. A mix (some allowed, held for approval or executed) is not."""
    results = res.get("results") or []
    return bool(results) and all(r.get("outcome") in NOT_DONE for r in results)


class Orchestrator:
    def __init__(self, db: OpDb, executor: Executor, lead_id: str = "agent-lead"):
        self.db, self.ex, self.lead_id = db, executor, lead_id
        self.on_boundary = None          # called between runs (never inside one); the worker uses it to apply owner changes that arrived during a cycle

    def boundary(self) -> None:
        if self.on_boundary is not None:
            self.on_boundary()

    def plan(self, events: list[dict], trigger: str = "heartbeat") -> dict:
        """One Lead run over a batch of events. Events are structured dicts from the scheduler/mail, not free text."""
        self.boundary()
        return self.ex.run(self.lead_id, {"product_id": events[0].get("product_id", "") if events else ""}, trigger, task={"events": events})

    def run_task(self, task_id: str) -> dict:
        self.boundary()
        row = self.db.one("SELECT to_agent, kind, payload, status FROM op_tasks WHERE task_id=?", (task_id,))
        if not row or row[3] != "queued":
            return {"status": "skipped"}
        lease = json.dumps({"lease": uuid.uuid4().hex})      # fencing token: only the worker that holds it may finish the task (a reclaimed slow worker may not overwrite the recovery)
        if self.db.execute("UPDATE op_tasks SET status='running', result=?, updated_at=? WHERE task_id=? AND status='queued'", (lease, utcnow(), task_id)).rowcount != 1:
            return {"status": "skipped"}
        payload = json.loads(row[2])
        try:
            res = self.ex.run(row[0], payload, row[1], task={"task_id": task_id, "kind": row[1], "payload": payload})
            st = "done" if res["status"] == "ok" else "failed"
        except Exception as e:  # recorded; never silently dropped
            res, st = {"status": "error", "error": f"{type(e).__name__}: {e}"}, "failed"
        if st == "done" and (row[0], row[1]) in RETRYABLE_TASKS and all_denied(res):
            res, st = {**res, "status": "all_denied", "reason": "every proposed action was denied by policy: no customer work was done"}, "failed"
        if self.db.execute("UPDATE op_tasks SET status=?, result=?, updated_at=? WHERE task_id=? AND status='running' AND result=?", (st, json.dumps(res, default=str), utcnow(), task_id, lease)).rowcount != 1:
            self.db.audit("task_lease_lost", task_id, "the task was reclaimed while this worker was still running; its result was not recorded")
        return res

    def drain(self, limit: int = 50) -> list[dict]:
        out = []
        for (tid,) in self.db.all("SELECT task_id FROM op_tasks WHERE status='queued' ORDER BY created_at, rowid LIMIT ?", (limit,)):
            out.append({"task_id": tid, **self.run_task(tid)})
        return out
